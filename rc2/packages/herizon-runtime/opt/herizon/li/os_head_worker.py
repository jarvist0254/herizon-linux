"""Private stdio worker for the command center's selected roots and models."""
import argparse
import contextlib
import json
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    # Trained command/workflow advice needs no personal-document grant.
    parser.add_argument('--root', action='append', type=Path, default=[])
    parser.add_argument('--state', type=Path, required=True)
    parser.add_argument('--registry', type=Path, required=True)
    parser.add_argument('--route-head', type=Path)
    args = parser.parse_args()
    from li.os_runtime import OfflineRuntime
    from li.os_assistant import OSAssistant
    assistant = OSAssistant(OfflineRuntime(args.root, args.state), args.registry)
    route_head = None
    for line in sys.stdin:
        request_id = None
        try:
            if len(line) > 16384:
                raise ValueError('worker request exceeds bound')
            value = json.loads(line)
            request_id = value.pop('request_id')
            if not isinstance(request_id, str) or not 1 <= len(request_id) <= 64:
                raise ValueError('invalid worker request identity')
            operation = value.pop('operation')
            if operation not in {'analyze', 'retrieve', 'autofill', 'observe'}:
                raise ValueError('unregistered head operation')
            from li.adaptive import policy
            if 'torch' in sys.modules:
                torch = sys.modules['torch']
                threads = policy()['head_threads']
                if torch.get_num_threads() != threads:
                    torch.set_num_threads(threads)
            from li.carbon_weights import request_cache
            with contextlib.redirect_stdout(sys.stderr), request_cache():
                if operation == 'observe':
                    if route_head is None and args.route_head:
                        from li.os_route_head import OSRouteHead
                        route_head = OSRouteHead(assistant.semantic(), args.route_head)
                    result = assistant.observe(**value, route_head=route_head)
                else:
                    result = getattr(assistant, operation)(**value)
                if operation == 'analyze' and args.route_head and result.get('state') == 'ADVISORY':
                    try:
                        if route_head is None:
                            from li.os_route_head import OSRouteHead
                            route_head = OSRouteHead(assistant.semantic(), args.route_head)
                        result['predictions']['os_route'] = route_head.predict(value['query'])
                    except Exception as exc:
                        result['route_head_state'] = 'DEGRADED'
                        result['route_head_reason'] = type(exc).__name__
            print(json.dumps({'request_id': request_id, 'result': result}), flush=True)
        except Exception as exc:
            print(json.dumps({'request_id': request_id, 'result': {'worker_error': type(exc).__name__}}), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
