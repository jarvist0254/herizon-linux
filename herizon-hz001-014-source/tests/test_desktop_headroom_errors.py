from types import SimpleNamespace
import pytest
from server.gateway import _desktop_receipt

MESSAGE = ('insufficient live operating GPU headroom: 724 MiB free; requires 1300 MiB. '
           'Free GPU memory or explicitly select the smaller-context mode.')

def project(error):
    return _desktop_receipt(SimpleNamespace(status='partial', error=error),
                            route='farm/operating:example-v1', display_name='Example')['error']

def test_preserves_safe_headroom_guidance():
    assert project(MESSAGE) == MESSAGE

@pytest.mark.parametrize('error', [MESSAGE+' token=secret', MESSAGE+'\n',
    MESSAGE.replace('724', '-1'), MESSAGE.replace('724', '999999999'),
    MESSAGE.replace('724', '1400'), 'E:/private/model token=secret'])
def test_rejects_noncanonical_diagnostics(error):
    assert project(error) == 'operation_failed'
