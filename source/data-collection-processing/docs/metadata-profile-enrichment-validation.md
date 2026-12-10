# v1.1 sandbox enrichment validation

This run uses the v1.1 runner and leaves the [fallback policy](metadata-profile-runner-v1.1.md#defaults-and-fallbacks) unchanged. The staged originals come from existing committed metadata jobs. The source profiles pin each original's SHA-256 and the exact evidence reviewed. No Athena publication, RDS update, or worker deployment is part of this run.

## Validation cases

| Original | Reference check | Expected evidence |
| --- | --- | --- |
| IFR press release, ME-02 | German prose. The release announces an IFR position paper on humanoid robots and prints 14 August 2025. | Original PDF page 1. A reviewed release event and assertion with exact source spans. The date is the reported release date, not necessarily the project's evidence-availability time. |
| MIIT release, ME-09 | Chinese prose. January–August 2026 **value added** in the covered electronic information manufacturing firms was reported to rise **15.7% year over year**, not a 15.7% increase in output or the third quarter. | Original HTML content path and exact wording. An English translation or thesis must preserve metric, period, and growth basis to pass content review. |
| IEA PVPS, ME-08 | Page 15, Table 2 gives China **34.54 GW annual** and **78.07 GW cumulative** installed capacity. The accompanying notes attribute data for PVPS countries to national experts. | Page and cell bounding boxes, raw values and units, and a linked methodology quote. The reviewed layout rule extracted three rows, so the full table row count and totals are not claimed. |
| FRED/ALFRED, ME-12 | The archived value for DTWEXBGS is **122.6503** for the observation dated 2026-11-13. | Native JSON Pointer and measurement-to-assertion linkage. The value is not treated as a narrative claim or extrapolated. |

The [structured and graph replay](../sandbox/semiotic/profile-contract-v1.1/reviewed-structured-graph-v1.json) passed the reviewed hard-value, locator, quote, and release-event checks. The event's historical eligibility remains false because the receipt does not provide the evidence-availability time used by this contract.

The [language replay](../sandbox/semiotic/profile-contract-v1.1/reviewed-validation-run.json) detected German, Chinese, and English on the three originals and left structured FRED values out of the language pipeline. Against the IEA original, it produced the original-English dependency candidate “PV market → break → several records” and retained an evidence span. This replay did not enable a translation or generation model. Run the checked-in verifier against it to reproduce the exact table, graph, and language assertions:

```bash
.venv-athena/bin/python verify_metadata_profile_enrichment.py sandbox/semiotic/profile-contract-v1.1/reviewed-validation-run.json
```

A separate [local-model trial](../sandbox/semiotic/profile-contract-v1.1/reviewed-enrichment-run.json) did not produce an accepted translation, thesis, or tone on the sampled originals. A [single reviewed Chinese-passage retry](../sandbox/semiotic/profile-contract-v1.1/reviewed-chinese-model-run.json) likewise returned no accepted English output. The runner kept those fields empty. The INT8 M2M100 weights were not staged on this controller and local conversion was stopped at the controller's test memory budget. This is an open model-validation gap, not a failure of the native table or graph checks.

## What is wired

- **Language** uses fastText on substantive text where the source has no valid language declaration. The staged Stanza models parse original English and Romanian. Other languages retain original provenance and get a coverage flag when an original grammar model or word tokenizer is unavailable. Original tokens and English tokens are stored by language. Translation uses staged M2M100 INT8 when available or an explicitly enabled local GGUF model. English thesis and tone use an optional local model and remain candidates. A thesis must be English, at most 19 words, and have a locatable original quote. Those checks don't establish semantic accuracy.
- **Tables** read native HTML and Excel grids and bounded PDF page regions. Inferred PDF layouts are candidates. A checked, source-specific layout can retain native cell coordinates as in the IEA example. Missing units, methodology, and totals are not guessed.
- **Graph linkage** connects an observation version to locatable evidence, reported measurements, assertions, and reviewed events. Matching reviewed event keys reconcile across inputs. Repeated material can share an evidence-origin group without establishing independent corroboration. The press release/filing/repeated news/interim appointment test is a synthetic test of that logic, not a real-world sample. Free-text relation discovery and comparison or dependency groups still require qualification.

The automated suite contains 15 v1.1 tests, including the 27 profile smoke subcases, and the 38 existing semiotic tests still pass.

## Reproduction

Run from the project directory. Choose a new output path to preserve previous results.

```bash
.venv-athena/bin/python -m unittest test_metadata_profile_runner test_metadata_profile_enrichment -v
base="$PWD/sandbox/semiotic/hybrid-assets"
export PYTHONPATH="$base/nlp:$base/packages"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
.venv-athena/bin/python metadata_profile_runner.py \
  --committed-handoff sandbox/semiotic/pilot-v1.2-handoff/handoff.json \
  --artifact-root sandbox/semiotic/pilot-v1.2-handoff/archive \
  --source-profiles sandbox/semiotic/profile-contract-v1.1/reviewed-source-profiles.json \
  --nlp-assets "$base/assets" \
  --output /tmp/metadata-profile-reviewed.json
```

For one-shot local generation, pass the model label plus `--local-completion` and `--local-gguf` for the staged llama.cpp executable and compatible Qwen GGUF. No outbound requests or new EC2 instances are required. Keep the passage budget small on the controller.
