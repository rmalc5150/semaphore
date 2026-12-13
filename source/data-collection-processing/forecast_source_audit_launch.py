"""Build the controller inventory and run the observation audit on m7i."""
import argparse

from forecast30_controller import DEST, OUT, ROOT, RUNTIME, get, put, remote, worker_connection
from forecast_source_inventory import build
from forecast_workflow import EXECUTION_ID, write


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execution', default='forecast-workflow-v1-2026-12-12')
    args = parser.parse_args()
    if not EXECUTION_ID.fullmatch(args.execution):
        parser.error('Invalid workflow execution ID')
    destination = OUT / 'source-audit'
    destination.mkdir(exist_ok=True)
    inventory = destination / 'inventory.json'
    write(inventory, build())
    with worker_connection() as ssh:
        for name in ('forecast_source_audit.py', 'forecast_workflow.py'):
            put(ssh, ROOT / name)
        put(ssh, inventory, 'source-audit-inventory.json')
        remote(ssh, [*RUNTIME, f'{DEST}/forecast_source_audit.py', DEST,
                     f'{DEST}/workflow-executions/{args.execution}', f'{DEST}/source-audit-inventory.json',
                     f'{DEST}/source-audit'], check=True)
        for name in ('sources.csv', 'tags-by-source.csv', 'report.json'):
            get(ssh, f'source-audit/{name}', destination / name)


if __name__ == '__main__':
    main()
