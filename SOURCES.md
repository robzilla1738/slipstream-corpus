# Slipstream source register (working draft)

Status: incomplete. Machine-readable source receipts live under local `data/source/`; public Git must not receive raw source payloads or private evidence.

## Admitted for bounded conversion

### webagentlab/webchain

- Revision: `59ab57fea3d6270c260b6603418afb93dee8c1ce`
- License evidence inspected: upstream LICENSE and README, CC BY 4.0 declaration
- Adapter: `src/import_webchain.py`
- Use: grade-B curated public web decisions after image/action alignment, supported-action parsing, geometry conversion, media decoding, sensitive-input rejection and OCR/pattern privacy screening
- Modifications: images normalized to WebP max width 768; model-generated reasoning/system prompt fields are not imported; unsupported or sensitive steps are skipped or quarantined; canonical steps are renumbered contiguously while original source IDs remain in provenance
- Attribution: Fan Sicheng and the WebChain authors


### cua-lite/GUI-360

- Revision: `c6195ff35021eebb35b1335893c2b6aa824aeadf`
- License evidence inspected: upstream README/license metadata, MIT lineage from vyokky/GUI-360
- Adapter: `src/import_gui360.py`
- Use: grade-B curated public desktop decisions from official `desktop/use/train` and `desktop/grounding.point/train` parquet shards after image/action alignment, supported-action parsing, normalized-coordinate scaling, sensitive-input rejection and OCR/pattern privacy screening
- Modifications: images normalized to WebP max width 768; inline reasoning and assistant prose are not imported; terminal Done messages become compact `report_result` targets; folded grounding members are unfolded; unsupported or sensitive steps are skipped or quarantined
- Attribution: GUI-360 authors and cua-lite converters

## Explicitly excluded

### macpaw-research/GUIrilla-Task

Publisher-described noncommercial terms. Excluded unless separate permission is documented.

## Under review / not yet imported

- xlangai/AgentNet (held: raw image archives exceed current VM storage budget; adapter incomplete)
- Chengheng/Webintosh
- showlab/ShowUI-web

### generated:native_workbench_fixture

- Revision: `native_workbench.v1`
- License evidence inspected: original generated fixture in this repository
- Adapter/collector: `fixtures/native/NativeWorkbench.swift`, `src/native_workbench.py`
- Use: grade-A generated native Mac work-order workflows using standard AppKit controls
- Modifications: synthetic values only; no owner data; independent event and submission state verification; final windows remain visible long enough for evidence capture
- Attribution: Slipstream generated fixture

### generated:web_invoice_fixture

- Revision: `web_invoice.v1`
- License evidence inspected: original generated fixture in this repository
- Adapter/collector: `src/invoice_fixture.py`, `src/invoicecollect.py`
- Use: grade-A generated controlled-web invoice review/approval workflows
- Modifications: synthetic vendors/invoices only; independent server-side approval payload verification
- Attribution: Slipstream generated fixture

### generated:web_ops_fixture

- Revision: `web_ops.v1`
- License evidence inspected: original generated fixture in this repository
- Adapter/collector: `src/ops_fixture.py`, `src/opscollect.py`
- Use: grade-A generated controlled-web operations workflows covering maintenance scheduling, safety incident intake, budget transfer, purchase requisition wizard, inventory reconciliation, equipment checkout, access recertification, quality inspection, contract renewal, and crew timesheet entry
- Modifications: synthetic business data only; independent server-side receipt verification; workflow-specific caps prevent dominance
- Attribution: Slipstream generated fixture
