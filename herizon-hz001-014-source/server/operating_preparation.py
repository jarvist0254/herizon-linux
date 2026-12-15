"""Reload an explicitly managed operating mode while its job owns the lease."""
import asyncio

from server.runtime_lease import owns_runtime_lease


async def prepare_operating_choice(controller, choice):
    if not owns_runtime_lease(controller.path):
        raise RuntimeError("operating preparation requires the shared runtime lease")

    def load():
        managed = controller.read_managed()
        if (managed.kind != "valid" or managed.route != choice.route or managed.tags != choice.tags):
            raise RuntimeError("This model was stopped or is not selected. Use Load selected or /model to enable it.")
        # Caller already holds the exact production lock. Calling .load() here
        # would nest the same SQLite lock and deadlock. _load retains all live
        # identity/context/headroom validation and failure cleanup.
        receipt = controller._load(choice)
        if receipt.status != "loaded":
            raise RuntimeError(f"Selected model could not be prepared ({receipt.status}; {receipt.error or 'validation failed'}). Use Load selected to retry.")
        return receipt

    worker = asyncio.create_task(asyncio.to_thread(load))
    cancelled = False
    # A blocking native load cannot be abandoned by cancelling its Python
    # awaiter: keep ownership until it returns, including repeated cancellation.
    while not worker.done():
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            cancelled = True
        except Exception:
            break
    if cancelled:
        if not worker.cancelled():
            worker.exception()  # retrieve a possible failure, never orphan it
        raise asyncio.CancelledError
    return worker.result()
