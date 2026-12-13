"""Execute a validated cockpit request on the m7i worker."""
from collections import Counter
from functools import partial
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
HOME = HERE.parent
CODE = HERE / 'control-code'
RUN = HOME / 'forecast-30000-2026-12-11'
sys.path[:0] = [str(CODE), str(RUN), str(HOME / 'runtime/packages'),
                str(HOME / 'v11-replay-2026-12-02/data-collection-processing'),
                str(HOME / 'v11-replay-2026-12-02/parser-packages'), str(HOME / 'hybrid/packages'), str(HOME / 'hybrid/nlp'),
                str(HOME / 'non-news-free-text-entities-2026-12-10/registry-packages'),
                str(HOME / 'isic-news-benchmark/independent-field-tests-dec08/gliner/packages')]
from forecast_configurations import select_configuration
from forecast_workflow import BUILTINS, WORKER, Workflow, clock, execute, load_condition, read, sha256, write


def workflow(request, output):
    config = select_configuration(request['configuration'])
    if config['fingerprint'] != request['fingerprint']:
        raise ValueError('The deployed configuration revision differs from the requested model plan')
    if config['key'] == '1@1':
        cutoff = clock(request['cutoff'])
        supplied = None
        if request.get('input'):
            supplied = output / 'conditional-input.json'
            write(supplied, request['input'])
        graph = Workflow(config['workflow'])
        handlers = BUILTINS.copy()
        adapter_hash = None
        if request['stage'] == 'K':
            import forecast_regime_diagnostic as regime
            handlers['K'] = partial(regime.regime_stage,hub=request['hub'],states=request['states'],iterations=request['iterations'])
            adapter_hash = sha256(Path(regime.__file__))
        write(output / 'progress.json', {'message':'Running the selected stage and its dependencies', 'stages':graph.order([request['stage']],bool(supplied))})
        jobs = execute(graph, RUN, output/'execution', cutoff, [request['stage']], handlers,
                       condition=load_condition(supplied, cutoff), configuration=config, test=request['test'],runner_version=adapter_hash)
        stage = jobs[request['stage']]
        return {'state':'complete' if stage['state']=='succeeded' else stage['state'], 'jobs':jobs,
                'cutoff':request['cutoff'], 'message':stage.get('reason','Workflow stage completed')}
    from experiments import archived_metrics

    tuning = {k:request[k] for k in ('epochs','learning_rate','ridge_alpha')}
    write(output / 'progress.json', {'message':'Calibrating on the configuration’s locked holdout'})
    path = output / 'evaluation.json'
    if config['key'] == '2@1':
        from forecast_eodhd_baseline import benchmark
        metrics = archived_metrics(benchmark(RUN, path, **tuning), 'eodhd')
    elif config['key'] == '3@1':
        from forecast_signal_lab import benchmark
        metrics = archived_metrics(benchmark(path, **tuning), 'synthetic')
    else:
        raise ValueError('Unknown calibration adapter')
    return {'state':'complete','metrics':metrics,'settings':tuning,'message':'Calibration metrics are available in ML experiments.'}


def source_replay(request, output):
    from forecast30_worker import depth, admit_one, extract_candidates

    source_id = request['source']
    engine = int(request['profile'].split('@')[0].removeprefix('ME-'))
    requested_field = request['field']
    limit = request['limit']
    cache = depth.cached_paths(RUN)
    seen = set()
    summary, parser_status, fields, evidence = Counter(), Counter(), Counter(), Counter()
    failures = Counter()
    for file in sorted((RUN/'batch-frames').glob('fresh-*.frame'), reverse=True):
        for row in depth.read_rows(file):
            if row['entry']['id'] != source_id or row['observation']['source_key'] != request['source_key']:
                continue
            observation = row['observation']['observation_id']
            if observation in seen:
                continue
            seen.add(observation)
            summary['checked'] += 1
            row['entry'] = {**row['entry'], 'profile':engine}
            write(output/'progress.json', {'message':f'Replaying archived original {summary["checked"]} of {limit}'})
            record = admit_one((row, cache, output))
            if record['status'] != 'admitted':
                failures[str(record.get('reason') or record['status'])[:250]] += 1
            else:
                summary['admitted'] += 1
                runner = record['runner']
                parser_status[runner['parser_id']] += 1
                for name, field in {f['field_path']:f for f in runner['field_records'] or []}.items():
                    if field['status'] in {'source_reported','deterministically_derived','model_candidate'}:
                        fields[name] += 1
                        evidence[name] += bool(field.get('evidence_ids'))
                if requested_field in {'purpose','isic_associated','isic_verified','isic_source_group','entity_mention'}:
                    _, mentions, isic, _ = depth.apply(record, output, cache)
                    semantic = {**isic, 'entity_mention':mentions, 'purpose':extract_candidates(record).get('purpose')}
                    fields[requested_field] += bool(semantic.get(requested_field))
            if summary['checked'] >= limit:
                break
        if summary['checked'] >= limit:
            break
    if not summary['checked']:
        return {'state':'blocked','message':'This route needs an archived candidate before a parser replay can run.'}
    return {'state':'complete' if summary['admitted'] else 'blocked', 'checked':summary['checked'],
            'admitted':summary['admitted'],'selected_profile':request['profile'],'parsers':dict(parser_status),
            'tag':requested_field,'rows_with_tag':fields[requested_field] if requested_field else None,
            'tags_with_values':len(fields),'field_rows_with_evidence':evidence[requested_field] if requested_field else None,
            'failures':dict(failures),'message':'Sandbox parser replay finished.'}


def main():
    if Path('/sys/devices/virtual/dmi/id/board_asset_tag').read_text().strip() != WORKER:
        raise SystemExit('Run cockpit jobs on m7i')
    output = Path(sys.argv[1])
    request = read(output/'request.json')['request']
    action = {'workflow':workflow, 'source_replay':source_replay}[request['action']]
    try:
        write(output/'result.json', action(request, output))
    except (ValueError, FileNotFoundError) as error:
        write(output/'result.json', {'state':'blocked', 'message':str(error)[:250]})
    except ModuleNotFoundError as error:
        write(output/'result.json', {'state':'blocked', 'message':f'Worker dependency {error.name} is unavailable.'})


if __name__ == '__main__':
    main()
