import pytest
from li.portable_bundle import build_bundle
from li.portable_bundle_v2 import build_bundle_v2, validate_bundle_v2


def empty():
    return dict(core=build_bundle(),project_details=[],refreshes=[],retrievals=[],changes=[],tests=[],
                project_preferences={'active_project_id':None},settings={'settings_present':False,'value':None},attachment_extraction=[])


def test_v2_envelope_preserves_v1_and_tamper_rejects():
    data=empty()
    bundle=build_bundle_v2(data)
    assert bundle['version']==2 and bundle['data']==data
    bundle['data']['settings']['value']={}
    with pytest.raises(ValueError): validate_bundle_v2(bundle)


def test_v2_unknown_category_and_version_reject():
    data=empty(); data['surprise']=[]
    with pytest.raises(ValueError): build_bundle_v2(data)
    bundle=build_bundle_v2(empty()); bundle['version']=1
    with pytest.raises(ValueError): validate_bundle_v2(bundle)


@pytest.mark.parametrize('category,row',[
    ('refreshes',{'id':True}),('retrievals',{'id':72}),
    ('project_details',{'project_id':'missing'}),
    ('attachment_extraction',{'id':'missing','extraction_status':'extracted','extracted_text':'x'}),
])
def test_v2_incomplete_or_dangling_extension_refused(category,row):
    data=empty(); data[category]=[row]
    with pytest.raises(ValueError): build_bundle_v2(data)
