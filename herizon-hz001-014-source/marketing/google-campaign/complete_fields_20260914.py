"""Scoped asset completion; no campaign activation, budget or bidding operations."""
import sys, json, hashlib, re
from pathlib import Path
from urllib.parse import urldefrag
import requests
from google.protobuf.json_format import MessageToDict
from google.ads.googleads.errors import GoogleAdsException
from google_sdk import sdk_client, query, HERE
from refresh_20260914 import definitions, CID, CAM, RESOURCE

OUT=HERE/'field-completion-20260914'
OUT.mkdir(exist_ok=True)
COMMON=[
('About JE Horizon','/about/','Meet the software company','Learn about our approach'),
('Product Support','/support/','Contact JE Horizon support','Get help with your product'),
('Send a Support Request','/support/#message','Describe your software question','Use the secure support form'),
('Support Questions','/support/#faq','Read answers to common questions','Find help before you subscribe'),
('Support Request Details','/support/#include','See what to include for support','Help us understand your issue'),
('Product Status','/status.html','Check current product status','Read availability information'),
('Development Roadmap','/roadmap/','See the product development plan','Distinguish plans from releases'),
('Explore JE Products','/#products','Compare our software products','Find tools for your workflow'),
('Software Privacy','/legal/privacy.html','Read how information is handled','Understand your privacy choices'),
('Terms of Service','/legal/terms.html','Review terms before subscribing','Read the software service terms'),
('Cookie Choices','/legal/cookies.html','Read website cookie information','Understand tracking choices'),
('JE Horizon Principles','/#principles','Learn about our software approach','Understand our design priorities'),
('Contact JE Horizon','/#contact','Find company contact options','Ask about our software products'),
('Your JE Horizon Account','/account/','Access your existing account','Manage your product access'),
('Sign In to Your Account','/sign-in/','Return to your JE Horizon account','Use your existing account details'),
('Create a JE Account','/sign-up/','Create your JE Horizon account','Follow the account setup steps'),
]
EXTRA={
'Wittlet': [('Local Conversations','#meet','See writing and conversation tools','Explore the desktop experience'),('Local AI on Your PC','#local-title','Read how local processing works','No cloud AI service required'),('Install Wittlet','#install','Follow the Windows setup steps','Check before installation'),('Wittlet Download','#download','Read release and download details','Check current version information')],
'PyRe': [('Desktop Workbench','#preview','See the Python control interface','Review the desktop preview'),('How PyRe Works','#how','Explore planning and supervision','Read about local execution'),('Local Run Workflow','#run','Inspect the workload run process','Learn about execution receipts'),('GPU Compatibility','#gpu-status','Check supported accelerator paths','Compatible code is required'),('PyRe Release Details','#release','Read current release information','Check before downloading')],
'FilePerch': [('File Search Features','#abilities','Explore local file search tools','Read about supported operations'),('FilePerch Screenshots','#gallery','See the Windows workbench','Explore search and reclaim views'),('Local Processing','#privacy','Read local processing details','Understand file privacy'),('Windows Requirements','#requirements','Check your Windows compatibility','Review hardware requirements'),('FilePerch Release Details','#release','Read current release information','Check before installation')],
'Lead Rescue': [('Missed-Call Calculator','#roi','Enter your own call assumptions','Estimates are not income promises'),('App Availability','#apps','Check desktop and mobile plans','Store releases are not live yet'),('Compare Contractor Tools','#compare','Compare the listed product scope','Read availability differences')],
}
CALLOUTS={
'Wittlet':['Local AI Conversations','No API Keys Required','Runs on Your CPU','You Approve File Access','Windows Desktop Companion','Ten Personalities','Eight Colorways','Tray-Friendly Interface','Email Drafting','Paragraph Rewriting','Permission-Based Files','Filename Keyword Search','Review Before Saving','Conflict Checks','Backup Before Edits','No Cloud AI Required','Local Conversation Memory','Choose Your Character','Monthly or Annual Plans','Included With FilePerch'],
'PyRe':['Local Python Workloads','CPU-First Execution','Durable Run Records','Wittlet Included','Resource Planning','Conservative GPU Routing','Windows Workbench','Execution Receipts','Sequential Runs','Parallel Runs','Local Process Supervision','Inspect Execution Plans','CPU Allocation Gauges','GPU Allocation Gauges','Workload Run History','Compatible GPU Workloads','Bring Trusted Python Code','Monthly or Annual Plans','Device-Bound License','Offline License Checks'],
'FilePerch':['Local File Search','Review Before Changes','Verified Archive Copies','Wittlet Included','Windows File Workbench','Search by Description','Local Metadata Indexing','Everything IPC Search','Manifest Search Fallback','Safe Reclaim Preview','Recycle Bin Cleanup','Source Files Preserved','SHA-256 Copy Receipts','Local Storage Assistant','Directory Autocomplete','Offline License Checks','Windows 10 and 11','Monthly or Annual Plans','Hardware-Bound License','Local Semantic Ranking'],
'Lead Rescue':['Contractor Waitlist','Voice-First Starter','Review AI Drafts','Visible Usage Caps','For Trade Business Owners','Plumbing Team Workflows','HVAC Team Workflows','Roofing Team Workflows','Starter and Pro Plans','One Lead Inbox','60 Starter Voice Minutes','120 Pro Voice Minutes','Pro Team Seats','Voice Usage Hard Caps','No Card for Waitlist','Business Line Is Optional','Separate SMS Registration','Customer Consent Required','Drafts Before Sending','Voice-First Receptionist'],
}
SNIPPETS={
'Wittlet':('Styles',['Orbit','Bloom','Bolt','Ember','Jester','Muse','Nova','Sage','Scout','Sentinel']),
'PyRe':('Types',['CPU execution','NVIDIA CUDA workloads','AMD ROCm workloads','Intel XPU workloads','Sequential execution','Parallel execution','Resource plans','Execution receipts','Process supervision','Local run records']),
'FilePerch':('Types',['Local file search','Semantic ranking','Filename search','Storage analysis','Safe Reclaim previews','Recycle Bin cleanup','Archive copy plans','Copy integrity receipts','Directory autocomplete','Manifest search']),
'Lead Rescue':('Types',['Plumbing businesses','HVAC businesses','Roofing businesses','Electrical businesses','Landscaping businesses','Cleaning businesses','Painting businesses','Handyman businesses','General contractors','Trade owner-operators']),
}

def desired():
    result=definitions()
    for name,g in result.items():
        key=name.split(' | ')[0]
        links=list(g['sitelinks'])
        candidates=[(t,g['url']+u,a,b) for t,u,a,b in EXTRA[key]]+[(t,'https://jehorizon.com'+u,a,b) for t,u,a,b in COMMON]
        for row in candidates:
            if len(links)==20: break
            if row[0] not in [s[0] for s in links] and row[1] not in [s[1] for s in links]: links.append(row)
        assert len(links)==20,(name,len(links))
        assert all(len(t)<=25 and len(a)<=35 and len(b)<=35 for t,u,a,b in links)
        g['sitelinks']=links;g['callouts']=CALLOUTS[key];g['snippet']=SNIPPETS[key]
        assert len(g['callouts'])==20 and len(set(g['callouts']))==20
        assert all(len(t)<=25 for t in g['callouts'])
        assert all(len(t)<=25 for t in g['snippet'][1])
    return result

def main():
    mode=sys.argv[1];wanted=desired()
    if mode=='offline': print('PASS: 20 sitelinks, 20 callouts, 10 snippet values per group');return
    c=sdk_client()
    def q(sql):return query(c,CID,sql)
    def save(name,rows): (OUT/name).write_text(json.dumps([MessageToDict(type(r).pb(r)) for r in rows],indent=2))
    current=q(f'SELECT campaign.status,campaign_budget.amount_micros FROM campaign WHERE campaign.id = {CAM}')[0]
    assert current.campaign.status.name=='PAUSED' and current.campaign_budget.amount_micros==10000000
    groups=q(f'SELECT ad_group.name,ad_group.resource_name,ad_group.status FROM ad_group WHERE campaign.id = {CAM} AND ad_group.status != REMOVED')
    assert len(groups)==4 and all(g.ad_group.status.name=='PAUSED' for g in groups)
    sql=f'SELECT campaign.id,ad_group.name,ad_group_asset.resource_name,ad_group_asset.status,ad_group_asset.field_type,asset.resource_name,asset.final_urls,asset.final_mobile_urls,asset.tracking_url_template,asset.final_url_suffix,asset.sitelink_asset.link_text,asset.sitelink_asset.description1,asset.sitelink_asset.description2,asset.callout_asset.callout_text,asset.structured_snippet_asset.header,asset.structured_snippet_asset.values,asset.image_asset.full_size.width_pixels,asset.image_asset.full_size.height_pixels FROM ad_group_asset WHERE campaign.id = {CAM} AND ad_group_asset.status != REMOVED'
    assets=q(sql)
    if mode=='verify':
        summary=[]
        for row in groups:
            name=row.ad_group.name;g=wanted[name];own=[x for x in assets if x.ad_group.name==name]
            links=[x for x in own if x.ad_group_asset.field_type.name=='SITELINK'];calls=[x for x in own if x.ad_group_asset.field_type.name=='CALLOUT'];snips=[x for x in own if x.ad_group_asset.field_type.name=='STRUCTURED_SNIPPET']
            assert len(links)==len(calls)==20 and len(snips)==1,(name,len(links),len(calls),len(snips))
            assert {x.asset.sitelink_asset.link_text for x in links}=={x[0] for x in g['sitelinks']}
            assert {x.asset.callout_asset.callout_text for x in calls}==set(g['callouts'])
            for x in links:
                d=next(s for s in g['sitelinks'] if s[0]==x.asset.sitelink_asset.link_text)
                assert list(x.asset.final_urls)==[d[1]] and list(x.asset.final_mobile_urls)==[d[1]]
                assert x.asset.sitelink_asset.description1==d[2] and x.asset.sitelink_asset.description2==d[3]
            assert list(snips[0].asset.structured_snippet_asset.values)==g['snippet'][1]
            summary.append({'group':name,'sitelinks':20,'callouts':20,'structured_snippets':1,'snippet_values':10,'images':sum(x.ad_group_asset.field_type.name=='AD_IMAGE' for x in own)})
        save('assets-readback.json',assets);(OUT/'summary.json').write_text(json.dumps(summary,indent=2));print(json.dumps(summary));return
    cache={}; checked=[]
    for g in wanted.values():
        for _,url,_,_ in g['sitelinks']:
            base,anchor=urldefrag(url)
            if base not in cache:cache[base]=requests.get(base,timeout=30)
            page=cache[base];assert page.status_code==200,(base,page.status_code)
            assert not anchor or re.search('id=.'+re.escape(anchor)+'.',page.text),url
            checked.append(url)
    (OUT/'links-checked.json').write_text(json.dumps(sorted(set(checked)),indent=2))
    if not (OUT/'assets-before.json').exists():save('assets-before.json',assets)
    ops=[];idx=-1000
    def op(kind):
        x=c.get_type('MutateOperation');ops.append(x);return getattr(x,kind+'_operation')
    for row in groups:
        name=row.ad_group.name;g=wanted[name];own=[x for x in assets if x.ad_group.name==name]
        for kind,items in [('SITELINK',g['sitelinks']),('CALLOUT',g['callouts']),('STRUCTURED_SNIPPET',[g['snippet']])]:
            for item in items:
                matches=[x for x in own if x.ad_group_asset.field_type.name==kind and ((kind=='SITELINK' and x.asset.sitelink_asset.link_text==item[0]) or (kind=='CALLOUT' and x.asset.callout_asset.callout_text==item) or (kind=='STRUCTURED_SNIPPET' and x.asset.structured_snippet_asset.header==item[0]))]
                assert len(matches)<=1
                if matches:
                    if kind!='SITELINK':continue
                    change=op('asset');a=change.update;a.resource_name=matches[0].asset.resource_name
                    change.update_mask.paths.extend(['final_urls','final_mobile_urls','sitelink_asset.description1','sitelink_asset.description2','tracking_url_template'])
                else:
                    a=op('asset').create;a.resource_name=f'customers/{CID}/assets/{idx}';idx-=1;a.name='JEH-FULL-20260914 '+name+' '+kind
                if kind=='SITELINK':
                    if not matches:a.sitelink_asset.link_text=item[0]
                    a.final_urls.append(item[1]);a.final_mobile_urls.append(item[1]);a.sitelink_asset.description1=item[2];a.sitelink_asset.description2=item[3];a.tracking_url_template='{lpurl}'
                elif kind=='CALLOUT':a.callout_asset.callout_text=item
                else:a.structured_snippet_asset.header=item[0];a.structured_snippet_asset.values.extend(item[1])
                if not matches:
                    link=op('ad_group_asset').create;link.ad_group=row.ad_group.resource_name;link.asset=a.resource_name;link.field_type=getattr(c.enums.AssetFieldTypeEnum,kind);link.status=c.enums.AssetLinkStatusEnum.PAUSED
    request=c.get_type('MutateGoogleAdsRequest');request.customer_id=CID;request.mutate_operations.extend(ops);request.partial_failure=False;request.validate_only=True
    service=c.get_service('GoogleAdsService');service.mutate(request=request);print('VALIDATED',len(ops))
    if mode=='apply':
        request.validate_only=False;res=service.mutate(request=request);(OUT/'text-mutation.json').write_text(json.dumps(MessageToDict(type(res).pb(res)),indent=2));(OUT/'desired.json').write_text(json.dumps(wanted,indent=2));print('APPLIED_TEXT_ASSETS_PAUSED')

if __name__=='__main__':
    try:main()
    except GoogleAdsException as e:
        print(json.dumps({'request_id':e.request_id,'errors':[{'code':str(x.error_code),'message':x.message,'location':str(x.location)} for x in e.failure.errors]}));sys.exit(2)
