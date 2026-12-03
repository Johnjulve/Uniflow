"""
Authoritative stock mutation domain service.
Enforces transactional concurrency locks (select_for_update), negative-stock validation,
and synchronous balance projection updates.
"""
import uuid
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.catalog.models import Product
from apps.inventory.exceptions import InsufficientStockError, InvalidMovementError
from apps.inventory.models import (
    AdjustmentReasonCategory,
    Location,
    MovementType,
    StockBalance,
    StockMovement,
)


def generate_movement_reference() -> str:
    """Generate an authoritative, unique movement reference string."""
    now_str = timezone.now().strftime("%Y%m%d")
    rand_suffix = uuid.uuid4().hex[:6].upper()
    return f"MOV-{now_str}-{rand_suffix}"


class StockMovementService:
    """
    Core transactional service for all inventory ledger changes.
    Direct updates to StockBalance outside this service are strictly prohibited.
    """

    @classmethod
    def record_quantity_operation(cls, *, product, location, operation, quantity, actor, reason=""):
        """Record a sale or manual stock addition against the locked current balance."""
        qty = Decimal(str(quantity))
        if qty <= 0 or operation not in ("SALE", "STOCK_IN"):
            raise InvalidMovementError("A positive quantity and valid operation are required.")
        is_sale = operation == "SALE"
        note = reason.strip() or ("Customer sale" if is_sale else "Manual stock addition")
        return cls.record_movement(
            product=product, location=location, actor=actor,
            movement_type=MovementType.ISSUE if is_sale else MovementType.POSITIVE_ADJUSTMENT,
            quantity=-qty if is_sale else qty,
            unit_sale_price=product.selling_price if is_sale else None,
            reason=f"[{'SOLD' if is_sale else 'STOCK_IN'}] {note}"[:255],
        )

    @classmethod
    def record_movement(
        cls,
        *,
        product: Product,
        location: Location,
        movement_type: str,
        quantity: Decimal,
        actor,
        unit_cost: Decimal | None = None,
        unit_sale_price: Decimal | None = None,
        reason: str = "",
        source_doc_type: str | None = None,
        source_doc_id: uuid.UUID | None = None,
        reversal_of: StockMovement | None = None,
        effective_at: timezone.datetime | None = None,
        movement_reference: str | None = None,
    ) -> StockMovement:
        """
        Record an immutable stock movement and synchronously update the balance projection.
        Acquires row-level database lock (select_for_update) inside an atomic transaction.
        """
        delta = Decimal(str(quantity))
        if delta == Decimal("0.00"):
            raise InvalidMovementError("Movement quantity cannot be zero.")

        if unit_cost is None:
            unit_cost = product.purchase_cost

        cost_val = Decimal(str(unit_cost))
        if cost_val < Decimal("0.00"):
            raise InvalidMovementError("Unit cost cannot be negative.")

        sale_price_val = (
            Decimal(str(unit_sale_price)) if unit_sale_price is not None else None
        )
        if sale_price_val is not None and sale_price_val < Decimal("0.00"):
            raise InvalidMovementError("Unit sale price cannot be negative.")

        ref = movement_reference or generate_movement_reference()
        eff_time = effective_at or timezone.now()

        with transaction.atomic():
            # 1. Acquire row-level lock on the StockBalance row
            balance, _ = StockBalance.objects.select_for_update().get_or_create(
                product=product,
                location=location,
                defaults={"current_quantity": Decimal("0.00")},
            )

            # 2. Check negative-stock business policy
            new_quantity = balance.current_quantity + delta
            allow_negative = getattr(settings, "ALLOW_NEGATIVE_STOCK", False)

            if abs(new_quantity) > Decimal("9999999999.99"):
                raise InvalidMovementError("Resulting stock balance exceeds the supported quantity limit.")
            if new_quantity < Decimal("0.00") and not allow_negative:
                raise InsufficientStockError(
                    f"Insufficient stock for SKU {product.sku} at {location.code}. "
                    f"Current balance: {balance.current_quantity}, requested delta: {delta}."
                )

            # 3. Create immutable StockMovement entry
            movement = StockMovement.objects.create(
                movement_reference=ref,
                product=product,
                location=location,
                movement_type=movement_type,
                quantity=delta,
                unit_cost=cost_val,
                unit_sale_price=sale_price_val,
                source_doc_type=source_doc_type,
                source_doc_id=source_doc_id,
                reason=reason or f"Stock operation: {movement_type}",
                actor=actor,
                reversal_of=reversal_of,
                effective_at=eff_time,
            )

            # 4. Synchronously update the projected balance
            balance.current_quantity = new_quantity
            balance.last_movement = movement
            balance.save(update_fields=["current_quantity", "last_movement", "updated_at"])

            return movement

    @classmethod
    def adjust_stock(
        cls,
        *,
        product: Product,
        location: Location,
        counted_quantity: Decimal,
        actor,
        reason: str = "",
        reason_category: str = "AUDIT",
    ) -> StockMovement:
        """
        Perform a physical cycle count adjustment to align projected balance with counted inventory.
        Supports categorized adjustment reasons (SOLD, AUDIT, DAMAGED, INTERNAL_USE, EXPIRED, OPENING, OTHER).
        When reason_category is SOLD and delta < 0, records an ISSUE movement recognizing actual sales.
        """
        target = Decimal(str(counted_quantity))
        if target < Decimal("0.00"):
            raise InvalidMovementError("Counted quantity cannot be negative.")

        with transaction.atomic():
            balance, _ = StockBalance.objects.select_for_update().get_or_create(
                product=product,
                location=location,
                defaults={"current_quantity": Decimal("0.00")},
            )

            delta = target - balance.current_quantity
            if delta == Decimal("0.00"):
                raise InvalidMovementError("Counted quantity matches current balance. No adjustment required.")

            clean_category = (reason_category or AdjustmentReasonCategory.AUDIT).strip().upper()
            if clean_category == AdjustmentReasonCategory.SOLD and delta > Decimal("0.00"):
                raise InvalidMovementError("Adjustment reason 'Sold' cannot increase stock balance.")

            m_type = (
                MovementType.ISSUE
                if clean_category == AdjustmentReasonCategory.SOLD
                else MovementType.POSITIVE_ADJUSTMENT
                if delta > Decimal("0.00")
                else MovementType.NEGATIVE_ADJUSTMENT
            )

            note = (reason or "").strip()
            if note.startswith(f"[{clean_category}]"):
                formatted_reason = note
            elif note:
                formatted_reason = f"[{clean_category}] {note}"
            else:
                formatted_reason = f"[{clean_category}] Cycle count adjustment ({delta:+.2f})"

            # Ensure formatted ledger reason never exceeds StockMovement.reason max_length (255)
            formatted_reason = formatted_reason[:255]

            return cls.record_movement(
                product=product,
                location=location,
                movement_type=m_type,
                quantity=delta,
                actor=actor,
                reason=formatted_reason,
                unit_sale_price=(
                    product.selling_price if m_type == MovementType.ISSUE else None
                ),
            )

    @classmethod
    def transfer_stock(
        cls,
        *,
        product: Product,
        source_location: Location,
        destination_location: Location,
        quantity: Decimal,
        actor,
        reason: str = "",
    ) -> tuple[StockMovement, StockMovement]:
        """
        Atomically transfer inventory between two storage locations.
        Enforces:
        - Source location and destination location must differ.
        - Transfer quantity must be strictly greater than zero.
        - Source location must hold sufficient stock (unless negative stock allowed).
        - Generates linked paired movements: TRANSFER_OUT (-quantity) and TRANSFER_IN (+quantity).
        - Preserves identical unit cost, guaranteeing zero net inventory valuation change.
        """
        qty = Decimal(str(quantity))
        if qty <= Decimal("0.00"):
            raise InvalidMovementError("Transfer quantity must be greater than zero.")

        if source_location.id == destination_location.id:
            raise InvalidMovementError("Source and destination locations must be different.")

        transfer_group_id = uuid.uuid4()
        now = timezone.now()
        cost = product.purchase_cost
        op_reason = reason.strip() or f"Transfer from {source_location.code} to {destination_location.code}"

        with transaction.atomic():
            # Acquire locks in deterministic order (by UUID) to prevent deadlock
            loc_ids = sorted([source_location.id, destination_location.id])
            for loc_id in loc_ids:
                StockBalance.objects.select_for_update().get_or_create(
                    product=product,
                    location_id=loc_id,
                    defaults={"current_quantity": Decimal("0.00")},
                )

            # Record TRANSFER_OUT from source
            movement_out = cls.record_movement(
                product=product,
                location=source_location,
                movement_type=MovementType.TRANSFER_OUT,
                quantity=-qty,
                actor=actor,
                unit_cost=cost,
                reason=op_reason,
                source_doc_type="STOCK_TRANSFER",
                source_doc_id=transfer_group_id,
                effective_at=now,
            )

            # Record TRANSFER_IN to destination
            movement_in = cls.record_movement(
                product=product,
                location=destination_location,
                movement_type=MovementType.TRANSFER_IN,
                quantity=qty,
                actor=actor,
                unit_cost=cost,
                reason=op_reason,
                source_doc_type="STOCK_TRANSFER",
                source_doc_id=transfer_group_id,
                effective_at=now,
            )

            return movement_out, movement_in
