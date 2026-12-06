"""Read-only purchase order and delivery tools for the second demo job."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from amber.tools.common import default_data_dir, read_source_rows
from amber.tools.registry import Risk, StrictToolModel, ToolRegistry, ToolSpec


class PurchaseOrderQueryInput(StrictToolModel):
    po_id: str | None = None
    vendor_id: str | None = None
    status: str | None = None


class DeliveryQueryInput(StrictToolModel):
    delivery_id: str | None = None
    po_id: str | None = None
    status: str | None = None


class SourcedRowsOutput(StrictToolModel):
    rows: list[dict[str, Any]]


class PurchasingTools:
    def __init__(self, data_dir: str | Path | None = None):
        self.data_dir = default_data_dir() if data_dir is None else Path(data_dir)

    def query_purchase_orders(self, args: PurchaseOrderQueryInput) -> dict[str, Any]:
        rows = []
        for line_number, values in read_source_rows(self.data_dir, "purchase_orders.csv"):
            if args.po_id is not None and values["po_id"] != args.po_id:
                continue
            if args.vendor_id is not None and values["vendor_id"] != args.vendor_id:
                continue
            if args.status is not None and values["status"] != args.status:
                continue
            rows.append({"source_ref": f"purchase_orders.csv:{line_number}", "values": values})
        return {"rows": rows}

    def query_deliveries(self, args: DeliveryQueryInput) -> dict[str, Any]:
        rows = []
        for line_number, values in read_source_rows(self.data_dir, "deliveries.csv"):
            if args.delivery_id is not None and values["delivery_id"] != args.delivery_id:
                continue
            if args.po_id is not None and values["po_id"] != args.po_id:
                continue
            if args.status is not None and values["status"] != args.status:
                continue
            rows.append({"source_ref": f"deliveries.csv:{line_number}", "values": values})
        return {"rows": rows}

    def register(self, registry: ToolRegistry) -> None:
        registry.register(ToolSpec(
            "po.query",
            "Query synthetic purchase orders with source line references.",
            PurchaseOrderQueryInput,
            SourcedRowsOutput,
            Risk.READ,
            self.query_purchase_orders,
        ))
        registry.register(ToolSpec(
            "delivery.query",
            "Query synthetic deliveries with source line references.",
            DeliveryQueryInput,
            SourcedRowsOutput,
            Risk.READ,
            self.query_deliveries,
        ))
