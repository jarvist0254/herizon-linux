"""Authenticated core delegation to its private typed file worker.

Public peers never enroll themselves or claim an internal principal. The core
enrolls its own kernel identity under the same durable owner-policy lock that
the worker borrows until its result is journaled and delivered.
"""
from __future__ import annotations

import os

from li import os_core_operations as ops
from li import os_core_policy as policy
from li.os_core_lease import HeldFileLease
from li.os_core_operation_binding import register_current_core
from li.os_core_operation_worker import invoke_worker


def parse_public_request(value):
    if type(value) is not dict or 'principal' in value:
        raise policy.PolicyError('invalid_operation_request', 'operation request cannot claim an internal principal')
    document = dict(value, principal={'kind': 'core_service', 'id': 'native-herizon-core'})
    try:
        ops.parse_operation_request(document)
    except ops.OperationAdapterError as exc:
        raise policy.PolicyError('invalid_operation_request', 'operation request failed the closed native schema') from exc
    return document


def dispatch(core, phase, arguments, auth):
    if os.geteuid() != 0 or not auth.allowed:
        raise policy.PolicyError('privileged_mode_required', 'native file effects require the authenticated root core')
    endpoint = os.path.join(os.path.dirname(core.config.socket_path), 'operations.sock')
    enrollment = os.path.join(os.path.dirname(core.config.policy_path), 'agent-identity.json')
    with core.authorization.lease(expected_generation=core.engine.policy.generation) as lease:
        with HeldFileLease.from_fd(lease.duplicate_fd(), core.config.policy_path+'.lock', expected_uid=0) as held:
            if not core._durable_policy_seen:
                # Persist the already-declared first-use default. Existing or
                # missing-after-initialization owner policy is never broadened.
                core.store.save(core.store.default_policy())
                core._durable_policy_seen = True
            try:
                register_current_core(enrollment, held)
            except ops.OperationAdapterError as exc:
                raise policy.PolicyError(exc.code, 'Native core identity enrollment refused or unavailable.') from exc
            try:
                result = invoke_worker(endpoint, phase, arguments, held)
            except (OSError, ops.OperationAdapterError) as exc:
                raise policy.PolicyError('operation_outcome_unavailable',
                    'Native worker outcome unavailable; retain the operation ID and inspect recovery before retrying.') from exc
            if not result['ok']:
                failure = result['error']
                raise policy.PolicyError(failure.get('code', 'operation_unavailable'),
                                         'Native typed operation refused or unavailable.')
            return dict(result['data'], authorized_policy_generation=lease.generation)
