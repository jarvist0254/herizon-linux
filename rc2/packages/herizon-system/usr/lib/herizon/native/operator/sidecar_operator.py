"""Bounded operator client for the existing sidecar management protocol."""
import argparse
import json
import os
import socket
import ssl
import stat
import sys
import time
from pathlib import Path
import sidecar_protocol as protocol

class UncertainResult(Exception):
    pass

_VERIFY_MESSAGES = frozenset({
    'CA cert does not include key usage extension',
    'Missing Authority Key Identifier', 'Missing Subject Key Identifier',
    'unable to get local issuer certificate', 'self-signed certificate',
    'certificate has expired', 'certificate is not yet valid',
    'unsuitable certificate purpose', 'invalid CA certificate',
})

def cert_failure_detail(error):
    code = getattr(error, 'verify_code', None)
    code = code if isinstance(code, int) and not isinstance(code, bool) else 'unknown'
    message = getattr(error, 'verify_message', '')
    message = message if message in _VERIFY_MESSAGES else 'verification failed (detail withheld)'
    return f'certificate verification failed: code={code}; {message}'


def verify_controller(cert, controller_id):
    if not protocol.is_id(controller_id):
        raise protocol.ProtocolError('identity_mismatch', 'controller id must be a UUID')
    return protocol.verify_identity_binding(cert, protocol.ROLE_CONTROLLER, controller_id)


def create_token_file(path):
    if os.name != 'posix' or not hasattr(os, 'O_NOFOLLOW') or not hasattr(os, 'O_DIRECTORY'):
        raise OSError('protected token output requires POSIX directory handles')
    path = Path(os.path.abspath(path))
    parts = path.parts
    directory = os.open(parts[0], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[1:-1]:
            next_dir = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = next_dir
        info = os.fstat(directory)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise OSError('token output parent must be caller-owned and mode 0700')
        return os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    finally:
        os.close(directory)


def request(config, operation, arguments, request_key):
    message = protocol.admin_request(operator_id=config.get('operator_id', ''), request_key=request_key,
                                     operation=operation, arguments=arguments)
    payload = protocol.encode(message)
    timeout = float(config['timeout_seconds'])
    if not 0 < timeout <= 120:
        raise ValueError('timeout_seconds must be in (0, 120]')
    ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=config['ca_bundle'])
    ctx.load_cert_chain(config['certificate'], config['key'])
    deadline = time.monotonic() + timeout
    def remaining():
        value = deadline - time.monotonic()
        if value <= 0:
            raise TimeoutError('request deadline exceeded')
        return value
    with socket.create_connection((config['host'], int(config['management_port'])), timeout=remaining()) as raw:
        raw.settimeout(remaining())
        with ctx.wrap_socket(raw, server_hostname=config['server_hostname']) as conn:
            verify_controller(conn.getpeercert(), config['controller_id'])
            try:
                conn.settimeout(remaining())
                conn.sendall(payload)
                return receive_reply(conn, deadline, config, operation, request_key)
            except (OSError, ValueError, protocol.ProtocolError) as error:
                raise UncertainResult(type(error).__name__) from error

def receive_reply(conn, deadline, config, operation, request_key):
            decoder = protocol.FrameDecoder()
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('request deadline exceeded')
                conn.settimeout(remaining)
                data = conn.recv(65536)
                if not data:
                    raise ConnectionError('connection closed before reply; effect may be uncertain')
                replies = list(decoder.feed(data))
                if not replies:
                    continue
                if len(replies) != 1:
                    raise ValueError('multiple replies received')
                reply = replies[0]
                if (reply['kind'] != 'admin_ack' or reply['operator_id'] != config['operator_id']
                    or reply['request_key'] != request_key or reply['operation'] != operation):
                    raise ValueError('reply identity or correlation mismatch; effect may be uncertain')
                if reply['outcome'] != 'ok':
                    raise RuntimeError('server refusal: ' + reply['code'])
                record = json.loads(reply['record_json'])
                if not isinstance(record, dict):
                    raise ValueError('invalid response record')
                return record


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, help='JSON endpoint and certificate paths')
    parser.add_argument('--request-key', required=True, help='stable non-secret request key')
    sub = parser.add_subparsers(dest='command', required=True)
    register = sub.add_parser('register')
    register.add_argument('--device-id', required=True)
    register.add_argument('--device-class', required=True)
    register.add_argument('--state-persisted', action='store_true')
    token = sub.add_parser('issue-token')
    token.add_argument('--device-id', required=True)
    token.add_argument('--ttl-seconds', type=float, required=True)
    token.add_argument('--output', required=True)
    status = sub.add_parser('device-status')
    status.add_argument('--device-id', required=True)
    dispatch = sub.add_parser('dispatch')
    dispatch.add_argument('--template-id', required=True)
    dispatch.add_argument('--params-json', required=True)
    dispatch.add_argument('--deadline-seconds', type=float, required=True)
    dispatch.add_argument('--target-device-id')
    job = sub.add_parser('job-status')
    job.add_argument('--job-id', required=True)
    cancel = sub.add_parser('cancel')
    cancel.add_argument('--job-id', required=True)
    cancel.add_argument('--reason', required=True)
    args = parser.parse_args(argv)
    fd = None
    try:
        with open(args.config, encoding='utf-8') as f:
            config = json.load(f)
        if args.command == 'register':
            operation = 'register_device'
            arguments = {'device_id': args.device_id, 'device_class': args.device_class, 'state_persisted': args.state_persisted}
        elif args.command == 'issue-token':
            operation = 'issue_enrollment_token'
            arguments = {'device_id': args.device_id, 'ttl_seconds': args.ttl_seconds}
            protocol.validate_arguments(operation, arguments)
            fd = create_token_file(args.output)
        elif args.command == 'device-status':
            operation = 'device_status'
            arguments = {'device_id': args.device_id}
        elif args.command == 'dispatch':
            operation = 'dispatch_job'
            arguments = {'request_key': args.request_key, 'template_id': args.template_id,
                         'params': json.loads(args.params_json), 'deadline_seconds': args.deadline_seconds,
                         'target_device_id': args.target_device_id}
        elif args.command == 'job-status':
            operation = 'job_status'
            arguments = {'job_id': args.job_id}
        else:
            operation = 'cancel_job'
            arguments = {'job_id': args.job_id, 'reason': args.reason}
        record = request(config, operation, arguments, args.request_key)
        if fd is not None:
            try:
                secret = record['token']
                if not isinstance(secret, str) or not protocol._VALIDATORS['token'](secret):
                    raise ValueError('invalid token')
                receipt = {'device_id': record['device_id'], 'expires_at': record['expires_at']}
                with os.fdopen(fd, 'w', encoding='utf-8') as output:
                    fd = None
                    output.write(secret + '\n')
                    output.flush()
                    os.fsync(output.fileno())
                record = receipt
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise UncertainResult('token issued but secure output failed: ' + type(error).__name__) from error
        print(json.dumps(record, sort_keys=True))
        return 0
    except UncertainResult as error:
        print('operator request failed: outcome uncertain (' + str(error) + '); do not automatically retry', file=sys.stderr)
        return 1
    except ssl.SSLCertVerificationError as error:
        print('operator request failed: ' + cert_failure_detail(error), file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, protocol.ProtocolError, RuntimeError) as error:
        print('operator request failed: ' + type(error).__name__ + ('; ' + str(error) if isinstance(error, RuntimeError) else ''), file=sys.stderr)
        return 1
    finally:
        if fd is not None:
            os.close(fd)

if __name__ == '__main__':
    raise SystemExit(main())
