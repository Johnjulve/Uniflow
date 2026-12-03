"""
Automated tests for inventory domain REST API endpoints:
- Locations (CRUD, role permissions)
- Balances (read-only queries, low-stock filter)
- Movements (read-only audit ledger)
- Adjustments (cycle count physical adjustment)
"""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.db import connection, connections
from django.urls import reverse
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from apps.accounts.models import User, UserRole
from apps.catalog.models import Category, Product
from apps.common.models import SyncMetadata, SyncOperationStatus
from apps.inventory.models import Location, MovementType, StockBalance, StockMovement
from apps.inventory.services import StockMovementService


@pytest.fixture
def api_client():
    return APIClient()


@pytest.fixture
def manager_user(db):
    return User.objects.create_user(
        username="inv_mgr_api",
        password="Password123!",
        role=UserRole.MANAGER,
    )


@pytest.fixture
def staff_user(db):
    return User.objects.create_user(
        username="inv_staff_api",
        password="Password123!",
        role=UserRole.STAFF,
    )


@pytest.fixture
def viewer_user(db):
    return User.objects.create_user(
        username="inv_viewer_api",
        password="Password123!",
        role=UserRole.VIEWER,
    )


@pytest.fixture
def location(db):
    return Location.objects.create(code="EAST-WH", name="East Distribution Hub")


@pytest.fixture
def product(db):
    cat = Category.objects.create(name="Electrical")
    return Product.objects.create(
        sku="SKU-BREAKER-15A",
        name="Circuit Breaker 15 Amp",
        category=cat,
        purchase_cost=Decimal("14.0000"),
        selling_price=Decimal("26.5000"),
        reorder_threshold=Decimal("10.00"),
    )


@pytest.mark.django_db
def test_quantity_operations_apply_delta_and_replay_safely(api_client, manager_user, staff_user, location, product):
    api_client.force_authenticate(manager_user)
    url = "/api/v1/inventory/adjustments/"
    add = {"product": str(product.pk), "location": str(location.pk), "operation": "STOCK_IN",
           "quantity": "11.00", "client_operation_id": str(uuid4())}
    first = api_client.post(url, add, format="json")
    assert first.status_code == 201
    assert first.data["balance"]["current_quantity"] == "11.00"
    assert first.data["movement"]["movement_type"] == "POSITIVE_ADJUSTMENT"
    replay = api_client.post(url, add, format="json")
    assert replay.status_code == 201
    assert replay.data == first.data
    assert StockMovement.objects.count() == 1
    sync = {"operations": [{"client_operation_id": add["client_operation_id"],
                            "operation_type": "STOCK_ADJUSTMENT",
                            "payload": {"product": str(product.pk), "location": str(location.pk),
                                        "counted_quantity": "99.00"}}]}
    denied = api_client.post("/api/v1/sync/push/", sync, format="json").data["results"][0]
    assert denied["status"] == "REJECTED"
    assert denied["result"] is None
    assert not denied["idempotent_replay"]
    conflict = api_client.post(url, {**add, "quantity": "12.00"}, format="json")
    assert conflict.status_code == 409
    staff_user.role = UserRole.MANAGER
    staff_user.save(update_fields=["role"])
    api_client.force_authenticate(staff_user)
    assert api_client.post(url, add, format="json").status_code == 409
    denied_other = api_client.post("/api/v1/sync/push/", sync, format="json").data["results"][0]
    assert denied_other["status"] == "REJECTED"
    assert denied_other["result"] is None
    api_client.force_authenticate(manager_user)
    sale = {**add, "operation": "SALE", "quantity": "3.00", "client_operation_id": str(uuid4())}
    sold = api_client.post(url, sale, format="json")
    assert sold.status_code == 201
    assert sold.data["balance"]["current_quantity"] == "8.00"
    assert sold.data["movement"]["movement_type"] == "ISSUE"
    assert Decimal(sold.data["movement"]["unit_sale_price"]) == product.selling_price
    assert StockMovement.objects.count() == 2
    product.archive()
    assert api_client.post(url, sale, format="json").data == sold.data
    assert api_client.post(url, {**sale, "client_operation_id": str(uuid4())}, format="json").status_code == 400


@pytest.mark.django_db
def test_quantity_operations_validate_and_roll_back(api_client, manager_user, viewer_user, location, product):
    api_client.force_authenticate(manager_user)
    url = "/api/v1/inventory/adjustments/"
    key = str(uuid4())
    sale = {"product": str(product.pk), "location": str(location.pk), "operation": "SALE",
            "quantity": "3.00", "client_operation_id": key}
    assert api_client.post(url, sale, format="json").status_code == 400
    assert not SyncMetadata.objects.filter(client_operation_id=key).exists()
    assert not StockMovement.objects.exists()
    assert api_client.post(url, {**sale, "quantity": "0"}, format="json").status_code == 400
    assert api_client.post(url, {**sale, "counted_quantity": "1"}, format="json").status_code == 400
    assert api_client.post(url, {k: v for k, v in sale.items() if k != "client_operation_id"}, format="json").status_code == 400
    SyncMetadata.objects.create(client_operation_id=key, actor=manager_user, operation_type="STOCK_ADJUSTMENT", status=SyncOperationStatus.COMMITTED)
    assert api_client.post(url, sale, format="json").status_code == 409
    api_client.force_authenticate(viewer_user)
    assert api_client.post(url, sale, format="json").status_code == 403


@pytest.mark.django_db
def test_quantity_addition_rejects_balance_overflow(api_client, manager_user, location, product):
    api_client.force_authenticate(manager_user)
    StockBalance.objects.create(product=product, location=location, current_quantity=Decimal("9999999999.99"))
    key = str(uuid4())
    response = api_client.post("/api/v1/inventory/adjustments/", {
        "product": str(product.pk), "location": str(location.pk), "operation": "STOCK_IN",
        "quantity": "0.01", "client_operation_id": key,
    }, format="json")
    assert response.status_code == 400
    assert not StockMovement.objects.exists()
    assert not SyncMetadata.objects.filter(client_operation_id=key).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("counted", ["3.00", "4.00"])
def test_sync_collision_after_initial_lookup_rolls_back(
    api_client, manager_user, location, product, counted
):
    api_client.force_authenticate(manager_user)
    operation_id = str(uuid4())
    added = api_client.post("/api/v1/inventory/adjustments/", {
        "product": str(product.pk), "location": str(location.pk), "operation": "STOCK_IN",
        "quantity": "3.00", "client_operation_id": operation_id,
    }, format="json")
    assert added.status_code == 201
    existing = SyncMetadata.objects.filter(client_operation_id=operation_id)
    missing = SyncMetadata.objects.none()
    sync = {"operations": [{"client_operation_id": operation_id,
                            "operation_type": "STOCK_ADJUSTMENT",
                            "payload": {"product": str(product.pk), "location": str(location.pk),
                                        "counted_quantity": counted}}]}
    # Simulate the winner committing immediately after sync's initial lookup.
    with patch.object(SyncMetadata.objects, "filter", side_effect=[missing, existing]):
        response = api_client.post("/api/v1/sync/push/", sync, format="json")
    result = response.data["results"][0]
    assert result["status"] == "REJECTED"
    assert result["result"] is None
    assert result["error"] == "Client operation ID is already in use."
    assert StockMovement.objects.count() == 1
    assert StockBalance.objects.get(product=product, location=location).current_quantity == Decimal("3.00")


@pytest.mark.django_db(transaction=True)
def test_concurrent_quantity_operations_on_postgresql(manager_user, location, product):
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL is required to test row locks")
    StockBalance.objects.create(product=product, location=location, current_quantity=Decimal("5.00"))

    def race(payloads):
        barrier = Barrier(2)

        def post(payload):
            try:
                client = APIClient()
                client.force_authenticate(manager_user)
                barrier.wait(timeout=10)
                result = client.post("/api/v1/inventory/adjustments/", payload, format="json")
                return result.status_code, result.data
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(post, payloads))

    sale = {"product": str(product.pk), "location": str(location.pk), "operation": "SALE",
            "quantity": "3.00", "client_operation_id": str(uuid4())}
    same = race([sale, sale])
    assert [item[0] for item in same] == [201, 201]
    assert same[0][1] == same[1][1]
    assert StockMovement.objects.count() == 1
    assert StockBalance.objects.get(product=product, location=location).current_quantity == Decimal("2.00")

    more = {**sale, "quantity": "2.00"}
    outcomes = race([{**more, "client_operation_id": str(uuid4())},
                     {**more, "client_operation_id": str(uuid4())}])
    assert sorted(item[0] for item in outcomes) == [201, 400]
    assert StockBalance.objects.get(product=product, location=location).current_quantity == Decimal("0.00")
    assert StockMovement.objects.count() == 2


@pytest.mark.django_db
def test_location_crud_permissions(api_client, manager_user, staff_user):
    mgr_token = Token.objects.create(user=manager_user)
    staff_token = Token.objects.create(user=staff_user)

    url = reverse("inventory:location-list")

    # Staff forbidden from creating location
    api_client.credentials(HTTP_AUTHORIZATION=f"Token {staff_token.key}")
    res_staff = api_client.post(url, {"code": "WEST-WH", "name": "West Warehouse"}, format="json")
    assert res_staff.status_code == status.HTTP_403_FORBIDDEN

    # Manager allowed to create location
    api_client.credentials(HTTP_AUTHORIZATION=f"Token {mgr_token.key}")
    res_mgr = api_client.post(url, {"code": "WEST-WH", "name": "West Warehouse"}, format="json")
    assert res_mgr.status_code == status.HTTP_201_CREATED
    assert res_mgr.data["code"] == "WEST-WH"


@pytest.mark.django_db
def test_stock_balances_list_and_low_stock_filter(api_client, staff_user, manager_user, location, product):
    token = Token.objects.create(user=staff_user)
    api_client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")

    # Initial receipt of 8 units (product reorder threshold is 10 -> is_low_stock = True)
    StockMovementService.record_movement(
        product=product,
        location=location,
        movement_type=MovementType.RECEIPT,
        quantity=Decimal("8.00"),
        actor=manager_user,
    )

    url = reverse("inventory:balance-list")
    res = api_client.get(url)
    assert res.status_code == status.HTTP_200_OK
    assert res.data["count"] == 1
    balance_item = res.data["results"][0]
    assert balance_item["product_sku"] == "SKU-BREAKER-15A"
    assert balance_item["current_quantity"] == "8.00"
    assert balance_item["is_low_stock"] is True

    # Filter with low_stock=true
    res_low = api_client.get(f"{url}?low_stock=true")
    assert res_low.status_code == status.HTTP_200_OK
    assert res_low.data["count"] == 1


@pytest.mark.django_db
def test_stock_movements_list(api_client, staff_user, manager_user, location, product):
    token = Token.objects.create(user=staff_user)
    api_client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")

    StockMovementService.record_movement(
        product=product,
        location=location,
        movement_type=MovementType.OPENING_BALANCE,
        quantity=Decimal("100.00"),
        actor=manager_user,
        reason="Initial setup",
    )

    url = reverse("inventory:movement-list")
    res = api_client.get(url)
    assert res.status_code == status.HTTP_200_OK
    assert res.data["count"] == 1
    movement_item = res.data["results"][0]
    assert movement_item["quantity"] == "100.00"
    assert movement_item["movement_type"] == "OPENING_BALANCE"
    assert movement_item["actor_name"] == "inv_mgr_api"


@pytest.mark.django_db
def test_stock_adjustment_by_staff_and_viewer_rejection(api_client, staff_user, viewer_user, location, product):
    staff_token = Token.objects.create(user=staff_user)
    viewer_token = Token.objects.create(user=viewer_user)

    url = reverse("inventory:adjustment")
    payload = {
        "product": str(product.id),
        "location": str(location.id),
        "counted_quantity": "42.00",
        "reason": "Annual stock audit cycle count",
    }

    # Viewer cannot adjust stock
    api_client.credentials(HTTP_AUTHORIZATION=f"Token {viewer_token.key}")
    res_viewer = api_client.post(url, payload, format="json")
    assert res_viewer.status_code == status.HTTP_403_FORBIDDEN

    # Staff CAN adjust stock
    api_client.credentials(HTTP_AUTHORIZATION=f"Token {staff_token.key}")
    res_staff = api_client.post(url, payload, format="json")
    assert res_staff.status_code == status.HTTP_201_CREATED
    assert res_staff.data["movement"]["movement_type"] == "POSITIVE_ADJUSTMENT"
    assert res_staff.data["movement"]["quantity"] == "42.00"
    assert res_staff.data["movement"]["unit_sale_price"] is None
    assert res_staff.data["balance"]["current_quantity"] == "42.00"

    # Redundant second adjustment with identical count is rejected
    res_redundant = api_client.post(url, payload, format="json")
    assert res_redundant.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.django_db
def test_sold_stock_adjustment_api_returns_sale_price_snapshot(
    api_client, staff_user, location, product
):
    StockMovementService.record_movement(
        product=product,
        location=location,
        movement_type=MovementType.OPENING_BALANCE,
        quantity=Decimal("10.00"),
        actor=staff_user,
        reason="Initial stock",
    )
    api_client.credentials(
        HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=staff_user).key}"
    )

    response = api_client.post(
        reverse("inventory:adjustment"),
        {
            "product": str(product.id),
            "location": str(location.id),
            "counted_quantity": "8.00",
            "reason_category": "SOLD",
            "reason": "Counter sale",
        },
        format="json",
    )

    assert response.status_code == status.HTTP_201_CREATED
    assert response.data["movement"]["movement_type"] == "ISSUE"
    assert response.data["movement"]["unit_sale_price"] == "26.5000"


@pytest.mark.django_db
def test_stock_transfer_api_success(api_client, staff_user, location, product):
    staff_token = Token.objects.create(user=staff_user)
    dest_loc = Location.objects.create(code="DEST-WH", name="Destination Warehouse")

    # Seed source balance
    StockMovementService.record_movement(
        product=product,
        location=location,
        movement_type=MovementType.OPENING_BALANCE,
        quantity=Decimal("50.00"),
        actor=staff_user,
    )

    url = reverse("inventory:transfer")
    payload = {
        "product": str(product.id),
        "source_location": str(location.id),
        "destination_location": str(dest_loc.id),
        "quantity": "20.00",
        "reason": "Replenishment transfer",
    }

    api_client.credentials(HTTP_AUTHORIZATION=f"Token {staff_token.key}")
    res = api_client.post(url, payload, format="json")

    assert res.status_code == status.HTTP_201_CREATED
    assert res.data["movement_out"]["movement_type"] == "TRANSFER_OUT"
    assert res.data["movement_out"]["quantity"] == "-20.00"
    assert res.data["movement_in"]["movement_type"] == "TRANSFER_IN"
    assert res.data["movement_in"]["quantity"] == "20.00"
    assert res.data["source_balance"]["current_quantity"] == "30.00"
    assert res.data["destination_balance"]["current_quantity"] == "20.00"


@pytest.mark.django_db
def test_stock_transfer_api_validation_errors(api_client, staff_user, location, product):
    staff_token = Token.objects.create(user=staff_user)
    api_client.credentials(HTTP_AUTHORIZATION=f"Token {staff_token.key}")

    url = reverse("inventory:transfer")

    # 1. Same source and destination
    res_same = api_client.post(
        url,
        {
            "product": str(product.id),
            "source_location": str(location.id),
            "destination_location": str(location.id),
            "quantity": "10.00",
        },
        format="json",
    )
    assert res_same.status_code == status.HTTP_400_BAD_REQUEST

    # 2. Zero or negative quantity
    dest_loc = Location.objects.create(code="DEST-WH2", name="Destination Warehouse 2")
    res_zero = api_client.post(
        url,
        {
            "product": str(product.id),
            "source_location": str(location.id),
            "destination_location": str(dest_loc.id),
            "quantity": "0.00",
        },
        format="json",
    )
    assert res_zero.status_code == status.HTTP_400_BAD_REQUEST
