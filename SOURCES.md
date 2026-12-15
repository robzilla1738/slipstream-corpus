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

## Explicitly excluded

### macpaw-research/GUIrilla-Task

Publisher-described noncommercial terms. Excluded unless separate permission is documented.

## Under review / not yet imported

- xlangai/AgentNet
- Chengheng/Webintosh
- showlab/ShowUI-web
