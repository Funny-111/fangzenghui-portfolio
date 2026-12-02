"""CLI for isolated dataset preparation, integrity checks and immutable evaluation reports."""
import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from evaluation.mysql_fixture import prepare
from evaluation.run import evaluate, verify_database


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['prepare','verify','run'])
    parser.add_argument('--runtime',type=Path,default=ROOT/'.saas-eval-v2')
    parser.add_argument('--port',type=int,default=13317)
    parser.add_argument('--split',choices=['dev','holdout'],default='dev')
    parser.add_argument('--mode',choices=['rules','model'],default='rules')
    parser.add_argument('--fixture',choices=['orders_v2','orders_v2.1'],default='orders_v2')
    parser.add_argument('--label')
    parser.add_argument('--report-dir',type=Path,default=None)
    args = parser.parse_args()
    if args.report_dir is None:
        args.report_dir = ROOT/'evaluation'/'reports'/args.fixture
    if args.action=='prepare':
        if not 1024 <= args.port <= 65535 or args.port in {3306,3307,13316}:
            parser.error('Use a separate non-production local port')
        prepare(args.runtime.resolve(),args.port)
    elif args.action=='verify':
        _,checks=asyncio.run(verify_database(args.runtime.resolve()))
        print(f'Snapshot verified: {checks["visible_table_checks"]} visible tables; {checks["denied_probes"]} denied probes.')
    else:
        if not args.label:
            parser.error('--label is required; existing report labels cannot be reused')
        asyncio.run(evaluate(args.runtime.resolve(),args.split,args.mode,args.label,args.report_dir.resolve(),args.fixture))


if __name__=='__main__':
    try:
        main()
    except Exception as error:
        # Do not print connection strings, provider errors or credentials in a failed run.
        print('Evaluation stopped safely:',type(error).__name__,file=sys.stderr)
        raise SystemExit(1)
