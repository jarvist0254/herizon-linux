import copy
import pytest

from os_image.verify_vm import validate_guest


def valid_report():
    return dict(state='PASS', firmware='bios', interfaces=['lo'], live_boot=True,
                container_detected=False, selftest={'state':'PASS'},
                ai={'state':'PASS', 'trained_outputs_exercised':13, 'trained_models_loaded':2,
                    'classifier_cases_passed':12,
                    'cpu_only':True, 'assets_verified':True, 'cited_answer_checked':True,
                    'autofill_checked':True, 'unsafe_intent_refused':True},
                citations_checked=True, receipt_files_checked=True)


def test_real_guest_contract_accepts_complete_evidence():
    validate_guest(valid_report(), 'bios')


@pytest.mark.parametrize('field,value', [('interfaces',['lo','eth0']), ('live_boot',False),
                                       ('container_detected',True), ('receipt_files_checked',False)])
def test_guest_contract_rejects_fake_or_partial_pass(field, value):
    report = valid_report(); report[field] = value
    with pytest.raises(ValueError):
        validate_guest(report, 'bios')


@pytest.mark.parametrize('field,value', [('trained_outputs_exercised',12), ('trained_models_loaded',0),
                                       ('assets_verified',False), ('cited_answer_checked',False),
                                       ('unsafe_intent_refused',False)])
def test_guest_model_contract_requires_actual_checks(field, value):
    report = valid_report(); report['ai'][field] = value
    with pytest.raises(ValueError):
        validate_guest(report, 'bios')


def test_bios_does_not_certify_efi():
    with pytest.raises(ValueError):
        validate_guest(valid_report(), 'efi')


def test_guest_classifier_execution_alone_is_not_correct_behavior():
    report=valid_report()
    report['ai']['classifier_cases_passed']=0
    with pytest.raises(ValueError):
        validate_guest(report,'bios')


def test_guest_inputs_must_match_the_built_artifact():
    report=valid_report()
    report['source_inputs_sha256']='f'*64
    report['ai']['model_registry_sha256']='e'*64
    with pytest.raises(ValueError):
        validate_guest(report,'bios', source_sha256='a'*64, models_sha256='b'*64)


def test_desktop_image_requires_fourteenth_output_and_real_desktop_controller_checks():
    report = valid_report()
    with pytest.raises(ValueError):
        validate_guest(report, 'bios', controller_sha256='c'*64)
    report['ai']['trained_outputs_exercised'] = 14
    report['desktop_controller'] = dict(state='PASS', cpu_only=True, default_off_checked=True,
        actual_head_preview_checked=True, typed_read_checked=True, off_children_stopped=True,
        xfce4_session_present=True, controller_registry_sha256='c'*64)
    validate_guest(report, 'bios', controller_sha256='c'*64)
    report['desktop_controller']['xfce4_session_present'] = False
    with pytest.raises(ValueError):
        validate_guest(report, 'bios', controller_sha256='c'*64)
