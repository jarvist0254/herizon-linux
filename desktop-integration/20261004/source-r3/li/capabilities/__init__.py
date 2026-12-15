"""Fail-closed Windows/OS capability broker foundation (JARVIS U11/U22/U23/U26).

Main reasoning models request capabilities through ``CapabilityBroker``.
A tiny CPU router is never the sole path — the broker is the shared gate.
Default decision is deny; only an explicit allowlist may succeed.
"""
from __future__ import annotations

from li.capabilities.broker import (
    ALLOWED_CAPABILITY_IDS,
    CapabilityBroker,
    CapabilityDecision,
    CapabilityId,
    CapabilityRequest,
    CapabilityResult,
    DeniedCapabilityError,
)
from li.capabilities.task_identity import (
    TaskIdentityCollision,
    TaskIdentityRecord,
    TaskIdentityRegistry,
    TaskIdentityValidationError,
)
from li.capabilities.windows_inventory import (
    AppInventoryError,
    AppInventorySource,
    AppPresenceState,
    InstalledAppRecord,
    enumerate_installed_apps,
)
from li.capabilities.action_contracts import (
    ActionContractError,
    ActionReceipt,
    ActionRequest,
    parse_action_receipt,
    parse_action_request,
)
from li.capabilities.action_runtime import (
    AUTHORITY_REFERENCE,
    WindowsActionRuntime,
    build_windows_binding_registry,
    verify_authenticode_signature,
)
from li.capabilities.action_service import (
    ActionPreparationError,
    ActionPreparationService,
    ActionProposal,
    parse_action_proposal,
)
from li.capabilities.file_transaction_contracts import (
    FileTransactionContractError,
    FileTransactionRequest,
    FileUndoRequest,
    parse_file_transaction_request,
    parse_file_undo_request,
)
from li.capabilities.windows_bindings import (
    ApplicationBinding,
    BindingError,
    FileSelection,
    RootBinding,
    WindowsBindingRegistry,
)
from li.capabilities.file_recovery_service import (
    FileRecoveryError,
    FileRecoveryProposal,
    FileRecoveryService,
    parse_file_recovery_options,
    parse_file_recovery_proposal,
)

__all__ = [
    "ALLOWED_CAPABILITY_IDS",
    "AUTHORITY_REFERENCE",
    "ActionContractError",
    "ActionPreparationError",
    "ActionPreparationService",
    "ActionProposal",
    "ActionReceipt",
    "ActionRequest",
    "ApplicationBinding",
    "AppInventoryError",
    "AppInventorySource",
    "AppPresenceState",
    "BindingError",
    "CapabilityBroker",
    "CapabilityDecision",
    "CapabilityId",
    "CapabilityRequest",
    "CapabilityResult",
    "DeniedCapabilityError",
    "FileSelection",
    "FileRecoveryError",
    "FileRecoveryProposal",
    "FileRecoveryService",
    "FileTransactionContractError",
    "FileTransactionRequest",
    "FileUndoRequest",
    "InstalledAppRecord",
    "RootBinding",
    "TaskIdentityCollision",
    "TaskIdentityRecord",
    "TaskIdentityRegistry",
    "TaskIdentityValidationError",
    "WindowsActionRuntime",
    "WindowsBindingRegistry",
    "build_windows_binding_registry",
    "enumerate_installed_apps",
    "parse_action_proposal",
    "parse_action_receipt",
    "parse_action_request",
    "parse_file_transaction_request",
    "parse_file_recovery_options",
    "parse_file_recovery_proposal",
    "parse_file_undo_request",
    "verify_authenticode_signature",
]
