import re
from uuid import UUID

from django.http import HttpResponse
from ninja import Path, Router

from apps.common.errors import DomainError
from apps.common.schemas import ActionInput, DocumentInput, ReasonInput
from apps.documents.posting import post_document
from apps.documents.services import (
    authorize_kind,
    create_document,
    get_document,
    replace_document,
    serialize,
    transition,
    visible_documents,
)
from apps.organizations.access import context
from apps.organizations.api import mutate

router = Router(tags=["Documents and posting"])
RESOURCE_KINDS = {
    "purchase-orders": "PURCHASE_ORDER",
    "goods-receipts": "RECEIPT",
    "supplier-invoices": "SUPPLIER_INVOICE",
    "sales-orders": "SALES_ORDER",
    "sales-invoices": "SALES_INVOICE",
    "customer-returns": "CUSTOMER_RETURN",
    "return-inspections": "RETURN_ACCEPTANCE",
    "supplier-returns": "SUPPLIER_RETURN",
    "credit-notes": "CREDIT_NOTE",
    "supplier-credits": "SUPPLIER_CREDIT",
    "stock/transfers": "TRANSFER",
    "stock/transfer-receipts": "TRANSFER_RECEIPT",
    "stock/counts": "COUNT",
    "stock/adjustments": "ADJUSTMENT",
    "stock/openings": "OPENING",
    "stock/cost-variances": "VARIANCE",
    "stock/impairments": "IMPAIRMENT",
}


def version(request):
    value = request.headers.get("If-Match")
    if value is None:
        return None
    if not re.fullmatch(r'"[1-9][0-9]*"', value):
        raise DomainError(
            "invalid_etag", 'If-Match must contain a quoted strong version such as "1".', 422
        )
    return int(value.strip('"'))


@router.get("/documents", response=dict)
def documents(
    request, org_id: Path[UUID], kind: str = "", status: str = "", limit: int = 50, offset: int = 0
):
    ctx = context(request, org_id, "documents.read")
    if not 1 <= limit <= 100 or not 0 <= offset <= 100000:
        raise DomainError("invalid_page", "Use limit 1-100 and a valid offset.", 422)
    query = visible_documents(ctx)
    if kind:
        query = query.filter(kind=kind)
    if status:
        query = query.filter(status=status)
    return {
        "total": query.count(),
        "items": [
            serialize(row)
            for row in query.order_by("-created_at", "id").prefetch_related("lines")[
                offset : offset + limit
            ]
        ],
    }


@router.get("/documents/{document_id}", response=dict)
def get(request, response: HttpResponse, org_id: Path[UUID], document_id: UUID):
    doc = get_document(context(request, org_id, "documents.read"), document_id)
    response["ETag"] = f'"{doc.version}"'
    return serialize(doc)


@router.put("/documents/{document_id}", response={200: dict, 201: dict, 202: dict})
def replace(request, org_id: Path[UUID], document_id: UUID, data: DocumentInput):
    ctx = context(request, org_id, "documents.write")
    authorize_kind(ctx, get_document(ctx, document_id).kind)
    expected = version(request)
    return mutate(
        request,
        ctx,
        "documents.replace",
        {"id": document_id, "version": expected, **data.model_dump()},
        lambda: serialize(replace_document(ctx, document_id, expected, data)),
    )


@router.post("/documents/{document_id}/actions", response={200: dict, 201: dict, 202: dict})
def action(request, org_id: Path[UUID], document_id: UUID, data: ActionInput):
    ctx = context(request, org_id, "documents.read")
    ctx.require("documents.approve" if data.action == "approve" else "documents.write")
    authorize_kind(ctx, get_document(ctx, document_id).kind)
    expected = version(request)
    return mutate(
        request,
        ctx,
        f"documents.{data.action}",
        {"id": document_id, "version": expected, **data.model_dump()},
        lambda: serialize(transition(ctx, document_id, expected, data.action, data.reason)),
    )


@router.post("/documents/{document_id}/post", response={200: dict, 201: dict, 202: dict})
def post(request, org_id: Path[UUID], document_id: UUID):
    ctx = context(request, org_id, "documents.post")
    authorize_kind(ctx, get_document(ctx, document_id).kind)
    return mutate(
        request,
        ctx,
        "documents.post",
        {"id": document_id},
        lambda: post_document(ctx, document_id),
    )


def _create_route(kind):
    def create(request, org_id: Path[UUID], data: DocumentInput):
        ctx = context(request, org_id, "documents.write")
        authorize_kind(ctx, kind)
        ctx.warehouse(data.warehouse_id)
        ctx.warehouse(data.destination_id)
        return mutate(
            request,
            ctx,
            f"documents.create.{kind}",
            data.model_dump(),
            lambda: serialize(create_document(ctx, kind, data)),
        )

    return create


def _list_route(kind):
    def listing(request, org_id: Path[UUID], limit: int = 50, offset: int = 0):
        return documents(request, org_id, kind=kind, limit=limit, offset=offset)

    return listing


def _post_route(kind):
    def posting(request, org_id: Path[UUID], document_id: UUID):
        ctx = context(request, org_id, "documents.post")
        if get_document(ctx, document_id).kind != kind:
            raise DomainError("not_found", "Document not found in this resource.", 404)
        return post(request, org_id, document_id)

    return posting


def _action_route(kind, action_name):
    def workflow(request, org_id: Path[UUID], document_id: UUID, data: ReasonInput):
        ctx = context(request, org_id, "documents.read")
        if get_document(ctx, document_id).kind != kind:
            raise DomainError("not_found", "Document not found in this resource.", 404)
        return action(
            request, org_id, document_id, ActionInput(action=action_name, reason=data.reason)
        )

    return workflow


for resource, kind in RESOURCE_KINDS.items():
    name = resource.replace("/", "_").replace("-", "_")
    router.add_api_operation(
        f"/{resource}",
        ["POST"],
        _create_route(kind),
        response={200: dict, 201: dict, 202: dict},
        operation_id=f"create_{name}",
    )
    router.add_api_operation(
        f"/{resource}", ["GET"], _list_route(kind), response=dict, operation_id=f"list_{name}"
    )
    router.add_api_operation(
        f"/{resource}/{{document_id}}/post",
        ["POST"],
        _post_route(kind),
        response={200: dict, 201: dict, 202: dict},
        operation_id=f"post_{name}",
    )
    for action_name in ["submit", "approve", "cancel"]:
        router.add_api_operation(
            f"/{resource}/{{document_id}}/{action_name}",
            ["POST"],
            _action_route(kind, action_name),
            response=dict,
            operation_id=f"{action_name}_{name}",
        )
