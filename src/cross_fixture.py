import json

CROSS_PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><title>Slipstream Handoff Reference</title><style>
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;background:#eef2f7;margin:0;padding:34px}.card{max-width:760px;margin:auto;background:white;border:1px solid #c9d4e1;border-radius:12px;padding:26px;box-shadow:0 8px 24px #7d899933}h1{font-size:23px;margin:0 0 8px}.label{font-size:12px;font-weight:700;color:#617083;text-transform:uppercase}.code{font-size:34px;font-family:Menlo,monospace;background:#f4f7fb;border:1px solid #b9c8d9;border-radius:8px;padding:16px;margin:14px 0;letter-spacing:1px}.note{color:#4f5d70;font-size:14px;line-height:1.45}.small{font-size:11px;color:#778397;margin-top:20px}
</style></head><body><div class="card"><h1>Project handoff reference</h1><div class="note">Copy the visible reference code into the open synthetic TextEdit handoff note, save the note, and leave its other lines unchanged. Episode __EPISODE__</div><div class="label">Reference code</div><div class="code" data-control="reference-code">__CODE__</div><div class="label">Owner</div><div class="code" data-control="owner" style="font-size:24px">__OWNER__</div><div class="label">Review date</div><div class="code" data-control="review-date" style="font-size:24px">__REVIEW_DATE__</div><div class="note">Distractor codes: __DISTRACTORS__</div><div class="small">Synthetic local fixture seed __SEED__; no external service.</div></div></body></html>"""


def render_cross_page(task):
    html = CROSS_PAGE.replace("__CODE__", task["reference_code"]).replace("__DISTRACTORS__", ", ".join(task["distractors"])).replace("__OWNER__", task.get("owner", "")).replace("__REVIEW_DATE__", task.get("review_date", "")).replace("__SEED__", str(task["seed"])).replace("__EPISODE__", task["episode_id"])
    return html.encode("utf-8")
