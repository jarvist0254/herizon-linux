"""One-shot approved paused campaign refresh. Validate before apply; retain provider evidence."""
import sys, json
from datetime import datetime, timezone
from google.protobuf.json_format import MessageToDict
from google_sdk import sdk_client, query, HERE

CID='3166448003'
CAM='24227564609'
RESOURCE=f'customers/{CID}/campaigns/{CAM}'

def definitions():
    groups=json.loads((HERE/'complete_assets.json').read_text())['groups']
    base=json.loads((HERE/'campaign.json').read_text())['ad_groups']
    for g in base:
        groups[g['name']].update({k:g[k] for k in ('url','path1','path2')})
    lead=groups['Lead Rescue | Contractor Follow-up']
    lead['headlines']=['Lead Rescue Waitlist','Voice-First Contractor Desk','Built for Busy Contractors','For Plumbing and HVAC Teams','Contractor Lead Follow-Up','One Inbox for New Leads','Explore Starter and Pro','AI Drafts You Can Review','Keep Missed Calls in View','For Roofing Business Owners','More Time for the Job','Voice Plans With Usage Caps','Customer SMS Is an Add-On','Join the Contractor Waitlist','Explore Your Receptionist']
    lead['descriptions']=['Explore voice-first Starter and Pro for trade businesses. Join the Lead Rescue waitlist.','Keep leads and AI drafts in one desk. Compare voice minutes, features and usage caps.','Customer SMS needs a separate Business Line, approved registration and customer consent.','Built for plumbing, HVAC and roofing owners. Join the waitlist; no card required.']
    lead['callouts']=['Contractor Waitlist','Voice-First Starter','Review AI Drafts','Visible Usage Caps']
    lead['sitelinks']=[['How the Desk Works',lead['url']+'#how','Explore contractor lead handling','Read the planned workflow'],['Starter and Pro Plans',lead['url']+'#pricing','Compare voice plans and usage caps','Customer texting is an add-on'],['Contractor Questions',lead['url']+'#faq','Read setup and availability notes','Check before joining'],['Join the Waitlist',lead['url']+'#waitlist','Register your business interest','No card required to join']]
    lead['audiences']=[80279,92913]
    lead['extra_keywords']=['contractor answering software','hvac answering software','plumbing answering software']
    py=groups['PyRe | Local Python Execution']
    py['headlines']=['PyRe by JE Horizon','Local Python Execution','Python Workload Controller','Plan Your Python Workloads','Keep Durable Run Records','Your Workload, Your Machine','Python Resource Planning','Conservative CPU/GPU Routing','Review Your Run History','CPU-First Execution','Bring Your Python Workload','Inspect the Execution Plan','Windows Python Workbench','Explore PyRe Subscriptions','Wittlet Included With PyRe']
    py['descriptions']=['Run trusted Python workloads locally with resource planning and durable run records.','Explore conservative CPU/GPU routing. Acceleration requires compatible code and hardware.','Inspect execution plans, supervise local jobs and review receipts in a Windows workbench.','Compare PyRe subscriptions and system requirements. Wittlet desktop companion is included.']
    py['callouts']=['Local Python Workloads','CPU-First Execution','Durable Run Records','Wittlet Included']
    fp=groups['FilePerch | Windows File Search']
    fp['headlines']=['FilePerch by JE Horizon','Local File Search for Windows','Find Files by Description','Search Beyond the Filename','Your Local Index, Searchable','Built for Windows Files','Review Before File Changes','Explore Safe Reclaim','Inspect Local File Paths','Find the File You Remember','Local Storage Workbench','Verified Archive Copies','Explore Subscription Plans','Wittlet Included','Your Files Stay on Your PC']
    fp['descriptions']=['Search Windows files by description. Explore FilePerch subscriptions and requirements.','Review cleanup candidates before changes. Safe Reclaim uses the Windows Recycle Bin.','Plan archive copies with integrity receipts. The copy workflow preserves source files.','Local file search and storage tools for Windows. Wittlet desktop companion is included.']
    fp['callouts']=['Local File Search','Review Before Changes','Verified Archive Copies','Wittlet Included']
    for g,product in [(py,'PyRe'),(fp,'FilePerch')]:
        g['sitelinks']=[[product+' Overview',g['url'],'Explore features and requirements','Find the right local workflow'],[product+' Plans',g['url']+'#pricing','Read current subscription options','Check terms before subscribing'],['Wittlet Included','https://jehorizon.com/wittlet/','Meet the desktop companion','Included with this subscription'],['About JE Horizon','https://jehorizon.com/about/','Read about our software products','Find company and support details']]
        g['audiences']=[80279,92507]
        g['extra_keywords']=[]
    groups['Wittlet | Local Desktop Companion']={'url':'https://jehorizon.com/wittlet/','path1':'wittlet','path2':'desktop-ai','headlines':['Wittlet Desktop Companion','A Little Wit on Your Desktop','Local AI for Windows','Your Desktop, More Personal','Find the Words With Wittlet','Draft and Rewrite Locally','No Cloud AI Required','Runs on Your CPU','Choose Your Companion','Ten Character Personalities','Review Edits Before Saving','Work With Files You Choose','Local Conversations','Explore Wittlet Plans','Meet Wittlet by JE Horizon'],'descriptions':['Meet a small Windows AI companion for conversations, writing and files you choose.','Draft emails and rewrite text with local AI. No cloud AI service or API keys required.','Choose a personality and colorway. Tuck Wittlet into the tray when you need more space.','Review supported document edits before saving. File access requires your permission.'],'callouts':['Local AI Conversations','No API Keys Required','Runs on Your CPU','You Approve File Access'],'sitelinks':[['Meet Wittlet','https://jehorizon.com/wittlet/','See the Windows desktop companion','Explore conversations and writing'],['Choose a Character','https://jehorizon.com/wittlet/#characters','Explore ten companion characters','Find a personality you like'],['Wittlet Plans','https://jehorizon.com/wittlet/#pricing','Compare subscription options','Read terms before subscribing'],['Windows Setup','https://jehorizon.com/wittlet/#setup','Check your PC requirements','Read the local setup details']],'audiences':[92507,80279],'extra_keywords':['wittlet','local ai desktop companion','windows ai desktop companion','offline ai writing assistant']}
    for s in groups['Wittlet | Local Desktop Companion']['sitelinks']:
        s[1]=s[1].replace('#characters','#personalize').replace('#setup','#specs')
    for g in groups.values():
        assert len(g['headlines'])==15 and len(set(g['headlines']))==15
        assert len(g['descriptions'])==4
        assert all(len(s)<=30 for s in g['headlines'])
        assert all(len(s)<=90 for s in g['descriptions'])
        assert all(len(s)<=25 for s in g['callouts'])
        assert all(len(s[0])<=25 and len(s[2])<=35 and len(s[3])<=35 for s in g['sitelinks'])
    return groups

def main():
    groups=definitions()
    if sys.argv[1]=='offline':
        print('COPY_LIMITS_PASS'); return
    c=sdk_client()
    def q(sql): return query(c,CID,sql)
    def save(name,rows): (HERE/name).write_text(json.dumps([MessageToDict(type(r).pb(r)) for r in rows],indent=2))
    current=q(f'SELECT campaign.status,campaign_budget.amount_micros,campaign.network_settings.target_google_search,campaign.network_settings.target_search_network,campaign.network_settings.target_content_network,campaign.geo_target_type_setting.positive_geo_target_type,campaign.final_url_suffix,campaign.targeting_setting.target_restrictions FROM campaign WHERE campaign.id = {CAM}')
    assert current[0].campaign.status.name=='PAUSED' and current[0].campaign_budget.amount_micros==10000000
    ads=q(f'SELECT ad_group.name,ad_group.id,ad_group.status,ad_group.targeting_setting.target_restrictions,ad_group_ad.status,ad_group_ad.ad.resource_name,ad_group_ad.ad.final_urls,ad_group_ad.ad.final_mobile_urls,ad_group_ad.ad.responsive_search_ad.headlines,ad_group_ad.ad.responsive_search_ad.descriptions,ad_group_ad.ad.responsive_search_ad.path1,ad_group_ad.ad.responsive_search_ad.path2,ad_group_ad.ad_strength,ad_group_ad.policy_summary.approval_status FROM ad_group_ad WHERE campaign.id = {CAM}')
    assets=q(f'SELECT campaign.id,ad_group.name,ad_group_asset.resource_name,ad_group_asset.status,ad_group_asset.field_type,asset.resource_name,asset.sitelink_asset.link_text,asset.sitelink_asset.description1,asset.sitelink_asset.description2,asset.callout_asset.callout_text,asset.final_urls FROM ad_group_asset WHERE campaign.id = {CAM} AND ad_group_asset.status != REMOVED')
    if sys.argv[1]=='verify':
        assert len(ads)==4 and {r.ad_group.name for r in ads}==set(groups)
        for r in ads:
            g=groups[r.ad_group.name]; rsa=r.ad_group_ad.ad.responsive_search_ad
            assert r.ad_group.status.name==r.ad_group_ad.status.name=='PAUSED'
            assert [a.text for a in rsa.headlines]==g['headlines'] and [a.text for a in rsa.descriptions]==g['descriptions']
            assert list(r.ad_group_ad.ad.final_urls)==[g['url']]
            assert any(t.targeting_dimension.name=='AUDIENCE' and t.bid_only for t in r.ad_group.targeting_setting.target_restrictions)
        audiences=q(f'SELECT ad_group.name,ad_group_criterion.user_interest.user_interest_category FROM ad_group_criterion WHERE campaign.id = {CAM} AND ad_group_criterion.type = USER_INTEREST')
        assert len(audiences)==8
        save('refresh-readback.json',ads); save('refresh-audiences.json',audiences); save('refresh-assets.json',assets); save('refresh-settings.json',current)
        print('VERIFIED: four paused ads, exact copy, eight Observation segments, USD10 average daily unchanged'); return
    assert len(ads)==3 and all(r.ad_group.status.name==r.ad_group_ad.status.name=='PAUSED' for r in ads)
    assert not current[0].campaign.targeting_setting.target_restrictions
    save('refresh-before-ads.json',ads); save('refresh-before-assets.json',assets); save('refresh-before-settings.json',current)
    ops=[]
    def op(kind):
        x=c.get_type('MutateOperation'); ops.append(x); return getattr(x,kind+'_operation')
    newname='Wittlet | Local Desktop Companion'
    new=op('ad_group').create; new.resource_name=f'customers/{CID}/adGroups/-1'; new.campaign=RESOURCE; new.name=newname; new.status=c.enums.AdGroupStatusEnum.PAUSED; new.type_=c.enums.AdGroupTypeEnum.SEARCH_STANDARD; new.cpc_bid_micros=750000
    resources={r.ad_group.name:r.ad_group.resource_name for r in ads}; resources[newname]=new.resource_name
    index=-100
    for name,g in groups.items():
        gr=resources[name]
        if name==newname:
            setting=new.targeting_setting
            aga=op('ad_group_ad').create; aga.ad_group=gr; aga.status=c.enums.AdGroupAdStatusEnum.PAUSED; ad=aga.ad
        else:
            change=op('ad_group'); change.update.resource_name=gr; setting=change.update.targeting_setting; change.update_mask.paths.append('targeting_setting.target_restrictions')
            old=next(r for r in ads if r.ad_group.name==name)
            setting.target_restrictions.extend([t for t in old.ad_group.targeting_setting.target_restrictions if t.targeting_dimension.name!='AUDIENCE'])
            change=op('ad'); ad=change.update; ad.resource_name=old.ad_group_ad.ad.resource_name
            change.update_mask.paths.extend(['final_urls','final_mobile_urls','responsive_search_ad.headlines','responsive_search_ad.descriptions','responsive_search_ad.path1','responsive_search_ad.path2'])
        setting.target_restrictions.append({'targeting_dimension':c.enums.TargetingDimensionEnum.AUDIENCE,'bid_only':True})
        ad.final_urls.append(g['url']); ad.final_mobile_urls.append(g['url'])
        ad.responsive_search_ad.path1=g['path1']; ad.responsive_search_ad.path2=g['path2']
        for field in ['headlines','descriptions']:
            for text in g[field]: getattr(ad.responsive_search_ad,field).append({'text':text})
        for aid in g['audiences']:
            ac=op('ad_group_criterion').create; ac.ad_group=gr; ac.user_interest.user_interest_category=f'customers/{CID}/userInterests/{aid}'
        for text in g['extra_keywords']:
            for match in ['EXACT','PHRASE']:
                k=op('ad_group_criterion').create; k.ad_group=gr; k.status=c.enums.AdGroupCriterionStatusEnum.PAUSED; k.keyword.text=text; k.keyword.match_type=getattr(c.enums.KeywordMatchTypeEnum,match)
        if name==newname:
            for text in ['crack','keygen','torrent','romantic chatbot','girlfriend','plumber near me']:
                k=op('ad_group_criterion').create; k.ad_group=gr; k.negative=True; k.keyword.text=text; k.keyword.match_type=c.enums.KeywordMatchTypeEnum.PHRASE
        for kind,items in [('SITELINK',g['sitelinks']),('CALLOUT',g['callouts'])]:
            for item in items:
                a=op('asset').create; a.resource_name=f'customers/{CID}/assets/{index}'; index-=1; a.name='JEH20260914 '+name+' '+kind
                if kind=='SITELINK':
                    a.sitelink_asset.link_text=item[0]; a.final_urls.append(item[1]); a.sitelink_asset.description1=item[2]; a.sitelink_asset.description2=item[3]
                else: a.callout_asset.callout_text=item
                link=op('ad_group_asset').create; link.ad_group=gr; link.asset=a.resource_name; link.field_type=getattr(c.enums.AssetFieldTypeEnum,kind); link.status=c.enums.AssetLinkStatusEnum.PAUSED
    for r in assets:
        if r.ad_group_asset.field_type.name in ['SITELINK','CALLOUT']: op('ad_group_asset').remove=r.ad_group_asset.resource_name
    request=c.get_type('MutateGoogleAdsRequest'); request.customer_id=CID; request.mutate_operations.extend(ops); request.partial_failure=False; request.validate_only=True
    service=c.get_service('GoogleAdsService'); service.mutate(request=request); print('REMOTE_VALIDATION_PASS',len(ops))
    if sys.argv[1]=='apply':
        request.validate_only=False; result=service.mutate(request=request)
        (HERE/'refresh-mutation-receipt.json').write_text(json.dumps(MessageToDict(type(result).pb(result)),indent=2))
        (HERE/'refresh-copy.json').write_text(json.dumps(groups,indent=2))
        print('APPLIED_PAUSED')

if __name__=='__main__': main()
