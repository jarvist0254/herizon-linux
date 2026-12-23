"""Single-instance, session-bus activation of the unprivileged chat window."""
import os
from PySide6.QtCore import ClassInfo, Slot
from PySide6.QtDBus import QDBus, QDBusAbstractAdaptor, QDBusConnection, QDBusMessage
from li.assistance_session import expected_session_token_from_env

SERVICE = 'org.jehorizon.HerizonChat'
PATH = '/org/jehorizon/HerizonChat'
INTERFACE = SERVICE

@ClassInfo(**{'D-Bus Interface': INTERFACE})
class ChatActivation(QDBusAbstractAdaptor):
    """Export only an idempotent window-restore operation, with no core actions."""
    @Slot(result=bool)
    def Restore(self):
        return self.parent().restore_chat()

def session_bus():
    return QDBusConnection.sessionBus()

def service_name() -> str:
    token = expected_session_token_from_env(os.environ)
    if token == '0' * 64:
        raise ValueError('Herizon chat restore requires a graphical session identity')
    return SERVICE + '.s' + token

def request_restore(bus) -> bool:
    message = QDBusMessage.createMethodCall(service_name(), PATH, INTERFACE, 'Restore')
    reply = bus.call(message, QDBus.CallMode.Block, 2000)
    return reply.type() == QDBusMessage.MessageType.ReplyMessage and reply.arguments() == [True]

def export_restore(bus, bubble):
    adaptor = ChatActivation(bubble)
    if not bus.registerObject(PATH, bubble, QDBusConnection.RegisterOption.ExportAdaptors):
        raise RuntimeError('Cannot export Herizon chat restore action')
    return adaptor
