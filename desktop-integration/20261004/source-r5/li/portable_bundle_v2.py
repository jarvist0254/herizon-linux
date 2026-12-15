"""Explicit full-native-state envelope; version1 contract remains unchanged."""
import copy
import hashlib
from li.portable_bundle import canonical_json, validate_bundle, validate_attachment_relative_path

FIELDS={
 'project_details':'project_id summary entrypoints config_notes source_hash current_hash updated_at',
 'refreshes':'id project_id status truth complete created_at manifest_generation verified_current mode',
 'retrievals':'id project_id source path_ref content_hash line_start line_end excerpt status created_at manifest_generation verified_at verified_current',
 'changes':'id project_id operation before_hash after_hash diff checkpoint_id created_at',
 'tests':'id project_id label command status evidence created_at',
 'attachment_extraction':'id extraction_status extracted_text',
}
CATEGORIES=set(FIELDS)|{'core','settings','project_preferences'}


def digest(value):
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def build_bundle_v2(data):
    value=copy.deepcopy(data)
    for category in FIELDS:
        if isinstance(value.get(category),list):
            value[category].sort(key=lambda row:str(row.get('id',row.get('project_id',''))))
    bundle={'version':2,'data':value,'digest':digest(value)}
    validate_bundle_v2(bundle)
    return bundle


def validate_bundle_v2(bundle):
    if not isinstance(bundle,dict) or set(bundle)!={'version','data','digest'} or type(bundle['version']) is not int or bundle['version']!=2:
        raise ValueError('invalid version2 envelope')
    data=bundle['data']
    if not isinstance(data,dict) or set(data)!=CATEGORIES or digest(data)!=bundle['digest']:
        raise ValueError('invalid version2 categories/digest')
    if not validate_bundle(data['core']).is_valid:
        raise ValueError('invalid version1 core')
    core=data['core']['data']
    projects={r['id'] for r in core['projects']}
    attachments={r['id']:r for r in core['attachments']}
    roots={r['logical_root_id'] for r in core['projects']}
    for category,names in FIELDS.items():
        rows=data[category]
        if not isinstance(rows,list): raise ValueError('category must be list')
        seen=set()
        for row in rows:
            if not isinstance(row,dict) or set(row)!=set(names.split()): raise ValueError('unsupported extension fields')
            identity=row.get('id',row.get('project_id'))
            expected=str if category in ('project_details','attachment_extraction') else int
            if type(identity) is not expected or identity in seen: raise ValueError('duplicate/invalid native ID')
            seen.add(identity)
            if category!='attachment_extraction' and (type(row['project_id']) is not str or row['project_id'] not in projects): raise ValueError('missing project reference')
            if category=='project_details' and any(not isinstance(row[key],list) or any(type(v) is not str for v in row[key]) for key in ('entrypoints','config_notes')): raise ValueError('invalid details arrays')
            if category in ('refreshes','retrievals') and (type(row['verified_current']) is not int or row['verified_current'] not in (0,1)): raise ValueError('invalid currentness')
            if category=='retrievals' and row['path_ref'] is not None:
                ref=row['path_ref']
                if not isinstance(ref,dict) or set(ref)!={'logical_root_id','relative_path','source_form'} or ref['logical_root_id'] not in roots or ref['source_form'] not in ('absolute','relative') or not validate_attachment_relative_path(ref['relative_path'])[0]: raise ValueError('invalid historical path reference')
            if category=='attachment_extraction':
                if identity not in attachments: raise ValueError('missing attachment reference')
                status,text=row['extraction_status'],row['extracted_text']
                kind=attachments[identity]['kind']
                valid=(kind=='image' and status=='not_applicable' and text is None) or (kind!='image' and status=='extracted' and type(text) is str) or (type(status) is str and status.startswith('failed:') and len(status)>7 and text is None)
                if not valid: raise ValueError('invalid extraction semantics')
        if category=='attachment_extraction' and seen!=set(attachments): raise ValueError('missing extraction records')
    prefs=data['project_preferences']
    if not isinstance(prefs,dict) or set(prefs)!={'active_project_id'} or (prefs['active_project_id'] is not None and prefs['active_project_id'] not in projects): raise ValueError('unselected active project')
    settings=data['settings']
    if not isinstance(settings,dict) or set(settings)!={'settings_present','value'} or type(settings['settings_present']) is not bool or (not settings['settings_present'] and settings['value'] is not None) or (settings['settings_present'] and not isinstance(settings['value'],dict)): raise ValueError('invalid settings presence')
