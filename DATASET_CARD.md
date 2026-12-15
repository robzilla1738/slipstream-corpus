# Slipstream-1M dataset card (pre-release working draft)

Status: **incomplete, not a release**. This card describes the corpus being built; final composition, audits, limitations and counts must be generated from the frozen release manifest before use.

## Intended use

Training data for a later vision-language computer-use model based on Qwen/Qwen3.5-2B-Base. The corpus maps a visible macOS or web observation plus task/history to one compact next action or short verifiable sequence.

## Current composition channels

- Controlled synthetic functional web fixtures generated and verified locally.
- Native macOS TextEdit synthetic document workflows generated and verified locally.
- Bounded curated imports from `webagentlab/webchain` Trace/Seed SFT windows after license, alignment, geometry, decoding and privacy admission checks. Imported rows are grade B unless independently environment-verified.

No human demonstration is claimed for generated local data. WebChain upstream describes human annotation; imported provenance retains that upstream claim rather than converting it into local human review.

## Grades

- A: intended effect and episode invariants pass independent environment checks.
- B: curated demonstration/grounding with source, alignment, geometry and media checks but no independent live outcome proof.
- C: diagnostic/preference only; excluded from positive SFT export.
- Excluded: legal, privacy, contamination, decoding, alignment or state-integrity failure.

## Known pre-release weaknesses

The corpus is far below one million decisions. Native, cross-app, public desktop, grounding, recovery, correction, concurrent-user, long-workflow and timed-challenge coverage is missing or very small. Template concentration is currently high. The sealed evaluation pack does not yet exist. No final release acceptance claim is made.

## Privacy and publication boundary

Generated local fixtures use synthetic identities and documents. Public imports are OCR/pattern screened at admission and audit samples are scanned locally. Corpus rows, screenshots, ledgers and raw upstream archives remain local unless separately authorized. This repository intentionally contains code, schemas, tests and documentation only.
