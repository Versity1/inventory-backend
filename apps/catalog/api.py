from uuid import UUID

from ninja import Path, Router

from apps.audit.services import record
from apps.catalog.models import (
    Barcode,
    Category,
    PriceList,
    PriceListItem,
    Product,
    Unit,
    UnitConversion,
)
from apps.common.errors import DomainError
from apps.common.money import decimal_value
from apps.common.schemas import (
    BarcodeInput,
    ConversionInput,
    Input,
    PriceListInput,
    ProductInput,
    UnitInput,
)
from apps.inventory.models import ValuationState
from apps.organizations.access import context, scoped
from apps.organizations.api import mutate

router = Router(tags=["Catalog"])


def product_dict(product):
    return {
        "id": str(product.id),
        "sku": product.sku,
        "name": product.name,
        "item_type": product.item_type,
        "base_unit_id": str(product.base_unit_id),
        "requires_lot": product.requires_lot,
        "requires_expiry": product.requires_expiry,
        "reorder_level": str(product.reorder_level),
        "active": product.active,
    }


@router.get("/units", response=dict)
def units(request, org_id: Path[UUID]):
    ctx = context(request, org_id, "catalog.read")
    return {
        "items": [
            {
                "id": str(row.id),
                "code": row.code,
                "name": row.name,
                "dimension": row.dimension,
                "precision": row.precision,
            }
            for row in Unit.objects.filter(organization=ctx.organization)
        ]
    }


@router.post("/units", response={200: dict, 201: dict, 202: dict})
def create_unit(request, org_id: Path[UUID], data: UnitInput):
    ctx = context(request, org_id, "catalog.write")

    def action():
        row = Unit.objects.create(
            organization=ctx.organization, **{**data.model_dump(), "code": data.code.upper()}
        )
        record(ctx, "unit.created", row)
        return {"id": str(row.id), "code": row.code}

    return mutate(request, ctx, "units.create", data.model_dump(), action)


@router.get("/products", response=dict)
def products(request, org_id: Path[UUID], search: str = "", limit: int = 50, offset: int = 0):
    ctx = context(request, org_id, "catalog.read")
    if not 1 <= limit <= 100 or not 0 <= offset <= 100000 or len(search) > 100:
        raise DomainError("invalid_page", "Invalid search/pagination parameters.", 422)
    query = Product.objects.filter(organization=ctx.organization).order_by("sku")
    if search:
        from django.db.models import Q

        query = query.filter(Q(sku__icontains=search) | Q(name__icontains=search))
    return {
        "total": query.count(),
        "items": [product_dict(row) for row in query[offset : offset + limit]],
    }


@router.get("/products/{product_id}", response=dict)
def product(request, org_id: Path[UUID], product_id: UUID):
    return product_dict(scoped(Product, context(request, org_id, "catalog.read"), product_id))


@router.post("/products", response={200: dict, 201: dict, 202: dict})
def create_product(request, org_id: Path[UUID], data: ProductInput):
    ctx = context(request, org_id, "catalog.write")

    def action():
        unit = scoped(Unit, ctx, data.base_unit_id)
        category = scoped(Category, ctx, data.category_id) if data.category_id else None
        if data.item_type != "STOCKED" and (data.requires_lot or data.requires_expiry):
            raise DomainError(
                "non_stock_tracking", "Only stocked products can require lot/expiry tracking.", 422
            )
        row = Product.objects.create(
            organization=ctx.organization,
            sku=data.sku.strip().upper(),
            name=data.name,
            item_type=data.item_type,
            base_unit=unit,
            category=category,
            requires_lot=data.requires_lot or data.requires_expiry,
            requires_expiry=data.requires_expiry,
            reorder_level=decimal_value(data.reorder_level),
        )
        if row.item_type == "STOCKED":
            ValuationState.objects.create(organization=ctx.organization, product=row)
        record(ctx, "product.created", row)
        return product_dict(row)

    return mutate(request, ctx, "products.create", data.model_dump(), action)


@router.post("/products/{product_id}/archive", response={200: dict, 201: dict, 202: dict})
def archive_product(request, org_id: Path[UUID], product_id: UUID):
    ctx = context(request, org_id, "catalog.write")

    def action():
        row = scoped(Product, ctx, product_id)
        row.active = False
        row.save(update_fields=["active"])
        record(ctx, "product.archived", row)
        return product_dict(row)

    return mutate(request, ctx, "product.archive", {"id": product_id}, action)


@router.post("/products/{product_id}/conversions", response={200: dict, 201: dict, 202: dict})
def conversion(request, org_id: Path[UUID], product_id: UUID, data: ConversionInput):
    ctx = context(request, org_id, "catalog.write")

    def action():
        product = scoped(Product, ctx, product_id)
        unit = scoped(Unit, ctx, data.unit_id)
        if unit.dimension != product.base_unit.dimension or unit.id == product.base_unit_id:
            raise DomainError(
                "invalid_conversion", "Use a different unit of the same dimension.", 422
            )
        row = UnitConversion.objects.create(
            organization=ctx.organization,
            product=product,
            unit=unit,
            factor=decimal_value(data.factor, allow_zero=False),
        )
        record(ctx, "unit_conversion.created", row)
        return {"id": str(row.id), "factor": str(row.factor)}

    return mutate(
        request, ctx, "conversion.create", {"product": product_id, **data.model_dump()}, action
    )


@router.post("/products/{product_id}/barcodes", response={200: dict, 201: dict, 202: dict})
def barcode(request, org_id: Path[UUID], product_id: UUID, data: BarcodeInput):
    ctx = context(request, org_id, "catalog.write")

    def action():
        product = scoped(Product, ctx, product_id)
        row = Barcode.objects.create(
            organization=ctx.organization, product=product, code=data.code.strip()
        )
        record(ctx, "barcode.created", row)
        return {"id": str(row.id), "code": row.code}

    return mutate(
        request, ctx, "barcode.create", {"product": product_id, **data.model_dump()}, action
    )


class CategoryInput(Input):
    name: str


@router.post("/categories", response={200: dict, 201: dict, 202: dict})
def category(request, org_id: Path[UUID], data: CategoryInput):
    ctx = context(request, org_id, "catalog.write")

    def action():
        if not data.name.strip() or len(data.name) > 100:
            raise DomainError(
                "invalid_category", "Category name must contain 1-100 characters.", 422
            )
        row = Category.objects.create(organization=ctx.organization, name=data.name)
        return {"id": str(row.id), "name": row.name}

    return mutate(request, ctx, "categories.create", data.model_dump(), action)


@router.post("/price-lists", response={200: dict, 201: dict, 202: dict})
def price_list(request, org_id: Path[UUID], data: PriceListInput):
    ctx = context(request, org_id, "catalog.write")

    def action():
        row = PriceList.objects.create(organization=ctx.organization, name=data.name)
        for item in data.items:
            product = scoped(Product, ctx, item.product_id)
            PriceListItem.objects.create(
                organization=ctx.organization,
                price_list=row,
                product=product,
                unit_price=decimal_value(item.unit_price),
            )
        record(ctx, "price_list.created", row)
        return {"id": str(row.id), "name": row.name}

    return mutate(request, ctx, "price-lists.create", data.model_dump(), action)


@router.get("/price-lists", response=dict)
def price_lists(request, org_id: Path[UUID]):
    ctx = context(request, org_id, "catalog.read")
    return {
        "items": [
            {
                "id": str(row.id),
                "name": row.name,
                "items": [
                    {"product_id": str(item.product_id), "unit_price": str(item.unit_price)}
                    for item in row.pricelistitem_set.all()
                ],
            }
            for row in PriceList.objects.filter(organization=ctx.organization).prefetch_related(
                "pricelistitem_set"
            )
        ]
    }
