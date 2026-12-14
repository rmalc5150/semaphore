# Semaphore Spot metadata worker

Semaphore runs on the On-Demand `m7i.large` instance `i-0bc32e0dd5683f801`. It keeps the private dashboard, source parsers, and job checkpoints. A separate persistent `g6.xlarge` Spot worker runs Qwen3.5-4B via CUDA and stops if interrupted. The old On-Demand training instance `i-087c6d18a68c3f92e` stays stopped.

## Provisioning

The Spot worker requires four **All G and VT Spot Instance Requests** vCPUs in `us-east-1`. AWS approved the increase from zero to four on December 13, 2026 under case `179717192300879`. Once the new quota took effect, the retry provisioned `i-0cece5947d8c591bb` in `us-east-1d` under persistent Spot request `sir-g9d811yg`.

To provision or repair the existing worker, run from the t3 controller:

```sh
python3 deploy_metadata_spot.py --runtime /tmp/semaphore-gpu-runtime/llama-b12248-cuda.tar.gz
```

Omit `--runtime` to download the pinned llama.cpp release. The installer also verifies its companion CUDA 12.8 libraries, which this worker image did not supply. The installer tries the existing VPC's eligible zones for one persistent Spot instance, with a ceiling of $0.8048/hour. It uses an NVIDIA-enabled Ubuntu AMI, encrypted EBS and a private IP. The GPU model binds to loopback. The controller can provision over SSH and the Semaphore submission key is restricted to forwarding the model port.

The December 13 smoke test verified the model checksum, explicit L4 selection, and 3,942 MiB of CUDA memory allocated by the inference process. Semaphore saved two evidence-linked subject–verb–object triples and one ISIC candidate from the test passage. A repeat submission reused the checkpoint. EC2 confirmed the worker stopped and its persistent Spot request reached `instance-stopped-by-user`. The worker retains the runtime and model on encrypted EBS between runs. Cold starts can take several minutes, and the submitter waits for the healthy model before processing.

## Run a parsed job

Start the provisioned Spot instance. On Semaphore, run:

```sh
~/semiotic-run/gpu-metadata/submit /path/to/parsed.jsonl /path/to/job-directory --profile passage
```

Use one JSON object per line. `passage` expects the existing parsed chunk fields `id`, `observation_id`, `text`, `page`, and `start`. It proposes grounded language, SVO, tone, coverage, and industry candidates. Preserve `source_key` and `artifact_sha256` when the parser supplies them. For admitted full articles, `--profile news` accepts the existing article shape with `observation_id`, `title`, `admission`, `artifact_sha256`, and `paragraphs` containing their original locators. It uses the shared entity and ISIC passes with the existing thesis, tone and framing checks.

The job directory holds `checkpoint.sqlite` during processing and `results.jsonl` on completion. After an interruption, restart the worker and rerun the same command. The input checksum and model configuration must match. Committed results are reused. Up to two model requests can be in flight. Candidate results and per-record failures stay in the job directory for review and reconciliation.
