"""Approved release preparation. Atomic, validate-first; never enables ad delivery."""
import sys,json,hashlib,re
from pathlib import Path
from urllib.parse import urldefrag
from concurrent.futures import ThreadPoolExecutor
import requests
from PIL import Image,ImageOps
from google.protobuf.json_format import MessageToDict
from google.ads.googleads.errors import GoogleAdsException
from google_sdk import sdk_client,query,HERE

CID='3166448003';CAM='24227564609';CR=f'customers/{CID}/campaigns/{CAM}'
NAME='Qovaryx | Options Analysis & Automation'
BASE='https://qovaryx.jehorizon.com/'
OUT=HERE/'qovaryx-release-20260915'
HEADLINES=['Qovaryx by JE Horizon','Options Analysis for Windows','Explore Trading Automation','Local Stock and Options Tools','Your PC. Your Market Research.','Explore the Options Chain','Review Strategy Workflows','CPU-Based Market Analysis','A Market Instrument for You','Explore Qovaryx Research','Inspect the Strategy Builder','Risk Controls and Order Views','See Qovaryx Screenshots','Follow the Next Release','Join the Qovaryx Release List']
DESCRIPTIONS=['Explore local stock and options analysis for Windows. Follow Qovaryx release updates.','Review options-chain, strategy and order-management screens before the next release.','Interested in trading automation? Explore the method, risk controls and release status.','Trading involves substantial risk of loss. No promised returns. Check release status.']
LINKS=[
('Qovaryx Overview','', 'Explore the market instrument','Local stock and options analysis'),
('Qovaryx Release List','download','Follow the next release','Check download availability'),
('Application Screenshots','#screens','Inspect the Windows interface','Options, strategies and order views'),
('The Evaluation Method','#method','Read how candidates are evaluated','Understand the research approach'),
('Research Library','research','Explore the public research notes','Read the reasoning and limitations'),
('Build Log','#channel','Follow the public build log','See the development process'),
('Next Release Status','#next','Check the release standard','No release date is promised'),
('Evaluation Approach','research/brutal-eval','Read about held-out evaluation','See why candidates are rejected'),
('Abstention Research','research/abstention-is-a-decision','Understand rejected candidates','Read the abstention approach'),
('Calibrated Conviction','research/calibrated-conviction','Explore confidence calibration','Read the research discussion'),
('Market Data Research','research/the-data-moat','Explore the data methodology','Read about historical coverage'),
('Specialist Model Design','research/specialist-cluster','Read the specialist architecture','Explore scoped model context'),
('Model Architecture','research/head-architecture-advances','Follow architecture development','Read the engineering notes'),
('Local CPU Approach','research/cpu-not-cloud','Learn about on-device analysis','Read the CPU design approach'),
('Local Ownership','research/sovereign-not-borrowed','Understand the local-first design','Read about operator control'),
('Qovaryx Changelog','changelog.html','Read published product changes','Check version and release notes'),
('Qovaryx Help','help.html','Find first-party product help','Read guidance for Qovaryx'),
('Trading Risk Disclosure','legal/risk.html','Understand stock and options risk','Read before using trading tools'),
('Qovaryx Privacy','legal/privacy.html','Review product privacy details','Understand information handling'),
('Qovaryx Terms','legal/terms.html','Read the Qovaryx software terms','Review before using the product')]
CALLOUTS=['Windows Market Tools','Local-First Analysis','CPU-Based Inference','Options Chain View','Strategy Builder','Order Management View','Risk Control Settings','Charts and Indicators','Fundamentals View','Inspect Rejected Ideas','Public Research Notes','Held-Out Evaluation','Release Updates','Operator-Controlled Tools','Stock and Options Focus','On-Device Model Weights','Read the Risk Disclosure','No Return Guarantees','First-Party Software','Explore Before Release']
SNIPPETS=['Options chain','Strategy builder','Charting','Order management','Fundamentals','Risk settings','Abstention ledger','Research notes','Local analysis','Release information']
TARGETS={
'Lead Rescue':('trade-business-owners',['contractor crm software','hvac business software','plumbing business software','electrical contractor software','roofing business crm','contractor receptionist software','contractor command center'],['plumber near me','hvac repair near me','roof repair near me','electrician near me','contractor jobs','apprenticeship','salary','cmd command prompt']),
'PyRe':('python-developers',['python workload manager','local python task runner','windows python workbench','python cpu gpu workload manager','python execution controller'],['python snake','python jobs','python salary','python course','python tutorial','funeral','cremation']),
'FilePerch':('windows-power-users',['windows semantic file search','local file search software','windows storage analysis software','file search by description','windows file organization software'],['file recovery service','fishing perch','data recovery near me','cloud storage hosting']),
'Wittlet':('local-ai-companion-users',['cute desktop ai companion','local ai desktop pet','offline desktop companion windows','private ai desktop companion','cute desktop assistant','wittlet companion'],['ai girlfriend','romantic chatbot','dating chatbot','animal adoption','plush toy']),
'Qovaryx':('options-automation-enthusiasts',['qovaryx','qovaryx options','options analysis software','automated options trading software','options strategy builder windows','local stock analysis software','systematic options trading tools','options trading automation'],['binary options','forex signals','cfd trading','guaranteed profit','risk free trading','get rich quick','crypto trading bot','stock tips','trading jobs'])}
SUFFIX='utm_source=google&utm_medium=cpc&utm_campaign=jehorizon_launch&utm_id={campaignid}&utm_content={adgroupid}-{creative}&utm_term={keyword}&product={_product}&audience={_audience}&stage={_stage}'

def save(name,value):
    OUT.mkdir(exist_ok=True)
    (OUT/name).write_text(json.dumps(value,indent=2),encoding='utf-8')
def rows_json(rows):return [MessageToDict(type(r).pb(r)) for r in rows]
def local_checks():
    assert len(HEADLINES)==15 and len(set(HEADLINES))==15
    assert len(DESCRIPTIONS)==4 and all(len(x)<=90 for x in DESCRIPTIONS)
    assert all(len(x)<=30 for x in HEADLINES),[(x,len(x)) for x in HEADLINES if len(x)>30]
    assert len(LINKS)==20 and len({x[1] for x in LINKS})==20
    assert all(len(t)<=25 and len(a)<=35 and len(b)<=35 for t,u,a,b in LINKS)
    assert len(CALLOUTS)==20 and all(len(x)<=25 for x in CALLOUTS)
    assert len(SNIPPETS)==10 and all(len(x)<=25 for x in SNIPPETS)
    def check(item):
        url=BASE+item[1];base,anchor=urldefrag(url)
        r=requests.get(base,timeout=25)
        assert r.status_code==200,(url,r.status_code)
        assert not anchor or re.search(r'id=[\"\x27]'+re.escape(anchor)+r'[\"\x27]',r.text),url
        return {'url':url,'status':r.status_code,'final_url':r.url,'sha256':hashlib.sha256(r.content).hexdigest()}
    with ThreadPoolExecutor(max_workers=5) as pool:save('landing-checks.json',list(pool.map(check,LINKS)))
    OUT.mkdir(exist_ok=True)
    src=Path('E:/python_gpu/jarvis_staging/20260907/qovaryx-site-source/assets/app-3.0/04-options.png')
    im=Image.open(src).convert('RGB')
    for name,size in [('options-square',(1200,1200)),('options-landscape',(1200,628))]:
        # Only format a real public application screenshot; no promotional overlays.
        ImageOps.fit(im,size,method=Image.Resampling.LANCZOS,centering=(0.35,0.5)).save(OUT/(name+'.jpg'),quality=95)
    save('copy-and-targets.json',{'headlines':HEADLINES,'descriptions':DESCRIPTIONS,'sitelinks':LINKS,'callouts':CALLOUTS,'snippet':SNIPPETS,'targeting':TARGETS,'image_source':str(src),'image_source_sha256':hashlib.sha256(src.read_bytes()).hexdigest()})

def main():
    mode=sys.argv[1]
    if mode=='offline':local_checks();print('OFFLINE_COPY_AND_20_DESTINATIONS_PASS');return
    c=sdk_client();q=lambda s:query(c,CID,s)
    state=q(f'SELECT campaign.status,campaign_budget.amount_micros FROM campaign WHERE campaign.id = {CAM}')[0]
    assert state.campaign.status.name=='PAUSED' and state.campaign_budget.amount_micros==10000000
    groups=q(f'SELECT ad_group.name,ad_group.resource_name,ad_group.status,ad_group.targeting_setting.target_restrictions FROM ad_group WHERE campaign.id = {CAM} AND ad_group.status != REMOVED')
    assert all(r.ad_group.status.name=='PAUSED' for r in groups)
    assets=q(f'SELECT campaign.id,ad_group.name,ad_group_asset.resource_name,ad_group_asset.field_type,ad_group_asset.status,ad_group_asset.primary_status,ad_group_asset.primary_status_reasons,asset.resource_name,asset.name,asset.sitelink_asset.link_text,asset.sitelink_asset.description1,asset.sitelink_asset.description2,asset.final_urls,asset.final_mobile_urls,asset.callout_asset.callout_text,asset.structured_snippet_asset.header,asset.structured_snippet_asset.values,asset.image_asset.full_size.width_pixels,asset.image_asset.full_size.height_pixels FROM ad_group_asset WHERE campaign.id = {CAM} AND ad_group_asset.status != REMOVED')
    ads=q(f'SELECT ad_group.name,ad_group_ad.status,ad_group_ad.policy_summary.approval_status,ad_group_ad.ad.resource_name,ad_group_ad.ad.final_urls,ad_group_ad.ad.final_mobile_urls,ad_group_ad.ad.tracking_url_template,ad_group_ad.ad.final_url_suffix,ad_group_ad.ad.url_custom_parameters,ad_group_ad.ad.responsive_search_ad.headlines,ad_group_ad.ad.responsive_search_ad.descriptions,ad_group_ad.ad.responsive_search_ad.path1,ad_group_ad.ad.responsive_search_ad.path2 FROM ad_group_ad WHERE campaign.id = {CAM} AND ad_group_ad.status != REMOVED')
    criteria=q(f'SELECT ad_group.name,ad_group_criterion.resource_name,ad_group_criterion.status,ad_group_criterion.negative,ad_group_criterion.keyword.text,ad_group_criterion.keyword.match_type,ad_group_criterion.user_interest.user_interest_category FROM ad_group_criterion WHERE campaign.id = {CAM} AND ad_group_criterion.status != REMOVED')
    ca=q(f'SELECT campaign.id,campaign_asset.resource_name,campaign_asset.status,campaign_asset.field_type,asset.resource_name,asset.text_asset.text FROM campaign_asset WHERE campaign.id = {CAM} AND campaign_asset.status != REMOVED')
    for title,rr in [('groups',groups),('assets',assets),('ads',ads),('criteria',criteria),('campaign-assets',ca)]:save(mode+'-'+title+'.json',rows_json(rr))
    assert all(r.ad_group_ad.status.name=='PAUSED' for r in ads)
    if mode=='verify':
        assert len(groups)==len(ads)==5
        own=[r for r in assets if r.ad_group.name==NAME]
        counts={t:sum(r.ad_group_asset.field_type.name==t for r in own) for t in ['SITELINK','CALLOUT','STRUCTURED_SNIPPET','AD_IMAGE']}
        assert counts=={'SITELINK':20,'CALLOUT':20,'STRUCTURED_SNIPPET':1,'AD_IMAGE':2},counts
        r=next(r for r in ads if r.ad_group.name==NAME);a=r.ad_group_ad.ad
        assert [x.text for x in a.responsive_search_ad.headlines]==HEADLINES and [x.text for x in a.responsive_search_ad.descriptions]==DESCRIPTIONS
        assert list(a.final_urls)==list(a.final_mobile_urls)==[BASE]
        assert a.tracking_url_template=='{lpurl}' and a.final_url_suffix==SUFFIX
        assert sum(r.ad_group_asset.field_type.name=='AD_IMAGE' for r in assets)==20
        assert not any(r.campaign_asset.field_type.name=='PRICE' for r in ca)
        for r in groups:
            assert any(t.targeting_dimension.name=='AUDIENCE' and t.bid_only for t in r.ad_group.targeting_setting.target_restrictions)
            key=r.ad_group.name.split(' | ')[0];aud,positives,negatives=TARGETS[key]
            cc=[x.ad_group_criterion for x in criteria if x.ad_group.name==r.ad_group.name]
            for word in positives:
                assert all(any(not x.negative and x.keyword.text==word and x.keyword.match_type.name==mt for x in cc) for mt in ['EXACT','PHRASE']),(key,word)
            for word in negatives:assert any(x.negative and x.keyword.text==word for x in cc),(key,word)
            ad=next(x.ad_group_ad.ad for x in ads if x.ad_group.name==r.ad_group.name)
            assert next(x.value for x in ad.url_custom_parameters if x.key=='audience')==aud
        for t,u,d1,d2 in LINKS:
            link=next(r.asset for r in own if r.asset.sitelink_asset.link_text==t)
            assert list(link.final_urls)==list(link.final_mobile_urls)==[BASE+u]
            assert link.sitelink_asset.description1==d1 and link.sitelink_asset.description2==d2
        assert {r.asset.callout_asset.callout_text for r in own if r.ad_group_asset.field_type.name=='CALLOUT'}==set(CALLOUTS)
        snippet=next(r.asset.structured_snippet_asset for r in own if r.ad_group_asset.field_type.name=='STRUCTURED_SNIPPET')
        assert list(snippet.values)==SNIPPETS
        assert all(r.ad_group_asset.status.name=='ENABLED' for r in own)
        assert {'BUSINESS_NAME','BUSINESS_LOGO','CALL'}.issubset({x.campaign_asset.field_type.name for x in ca})
        assert {x.ad_group_criterion.user_interest.user_interest_category.rsplit('/',1)[-1] for x in criteria if x.ad_group.name==NAME and x.ad_group_criterion.user_interest.user_interest_category}=={'80149','92601'}
        assert {(x.asset.image_asset.full_size.width_pixels,x.asset.image_asset.full_size.height_pixels) for x in own if x.ad_group_asset.field_type.name=='AD_IMAGE'}=={(1200,1200),(1200,628)}
        qrow=next(x for x in ads if x.ad_group.name==NAME)
        summary={'groups':5,'all_groups_and_ads':'PAUSED','qovaryx_group':next(x.ad_group.resource_name for x in groups if x.ad_group.name==NAME),'qovaryx_assets':counts,'qovaryx_ad_policy':qrow.ad_group_ad.policy_summary.approval_status.name,'daily_budget_usd':10,'campaign_images':20}
        save('summary.json',summary);print(json.dumps(summary));return
    assert len(groups)==4 and not any(r.ad_group.name==NAME for r in groups),'Already created; verify instead'
    local_checks()
    ops=[]
    def op(kind):
        x=c.get_type('MutateOperation');ops.append(x);return getattr(x,kind+'_operation')
    gr=op('ad_group').create;gr.resource_name=f'customers/{CID}/adGroups/-501';gr.campaign=CR;gr.name=NAME;gr.status=c.enums.AdGroupStatusEnum.PAUSED;gr.type_=c.enums.AdGroupTypeEnum.SEARCH_STANDARD;gr.cpc_bid_micros=750000
    gr.targeting_setting.target_restrictions.append({'targeting_dimension':c.enums.TargetingDimensionEnum.AUDIENCE,'bid_only':True})
    newad=op('ad_group_ad').create;newad.ad_group=gr.resource_name;newad.status=c.enums.AdGroupAdStatusEnum.PAUSED
    newad.ad.final_urls.append(BASE);newad.ad.final_mobile_urls.append(BASE);rsa=newad.ad.responsive_search_ad;rsa.path1='qovaryx';rsa.path2='options-tools'
    rsa.headlines.extend([{'text':x} for x in HEADLINES]);rsa.descriptions.extend([{'text':x} for x in DESCRIPTIONS])
    bykey={r.ad_group.name.split(' | ')[0]:r.ad_group.resource_name for r in groups};bykey['Qovaryx']=gr.resource_name
    for key,(aud,positives,negatives) in TARGETS.items():
        existing=[x.ad_group_criterion for x in criteria if x.ad_group.name.startswith(key+' | ')]
        for negative,words,matches in [(False,positives,['EXACT','PHRASE']),(True,negatives,['PHRASE'])]:
            for word in words:
                for match in matches:
                    if any(x.negative==negative and x.keyword.text==word and x.keyword.match_type.name==match for x in existing):continue
                    x=op('ad_group_criterion').create;x.ad_group=bykey[key];x.negative=negative;x.keyword.text=word;x.keyword.match_type=getattr(c.enums.KeywordMatchTypeEnum,match)
                    if not negative:x.status=c.enums.AdGroupCriterionStatusEnum.PAUSED
        if key=='Qovaryx':ad=newad.ad
        else:
            change=op('ad');ad=change.update;ad.resource_name=next(r.ad_group_ad.ad.resource_name for r in ads if r.ad_group.name.startswith(key+' | '));change.update_mask.paths.extend(['tracking_url_template','final_url_suffix','url_custom_parameters'])
            ad.url_custom_parameters.extend([p for p in next(r.ad_group_ad.ad for r in ads if r.ad_group.name.startswith(key+' | ')).url_custom_parameters if p.key not in ['product','audience','stage']])
        ad.tracking_url_template='{lpurl}';ad.final_url_suffix=SUFFIX
        for k,v in [('product',key.lower().replace(' ','-')),('audience',aud),('stage','release-prep' if key=='Qovaryx' else 'waitlist' if key=='Lead Rescue' else 'subscription')]:ad.url_custom_parameters.append({'key':k,'value':v})
    for aid in [80149,92601]:
        x=op('ad_group_criterion').create;x.ad_group=gr.resource_name;x.user_interest.user_interest_category=f'customers/{CID}/userInterests/{aid}'
    ix=-5000
    def asset(kind):
        nonlocal ix
        a=op('asset').create;a.resource_name=f'customers/{CID}/assets/{ix}';ix-=1;a.name='JEH-QOV-20260915 '+kind
        link=op('ad_group_asset').create;link.ad_group=gr.resource_name;link.asset=a.resource_name;link.field_type=getattr(c.enums.AssetFieldTypeEnum,kind);link.status=c.enums.AssetLinkStatusEnum.ENABLED
        return a
    for title,url,d1,d2 in LINKS:
        a=asset('SITELINK');a.sitelink_asset.link_text=title;a.sitelink_asset.description1=d1;a.sitelink_asset.description2=d2;a.final_urls.append(BASE+url);a.final_mobile_urls.append(BASE+url)
    for word in CALLOUTS:asset('CALLOUT').callout_asset.callout_text=word
    a=asset('STRUCTURED_SNIPPET');a.structured_snippet_asset.header='Types';a.structured_snippet_asset.values.extend(SNIPPETS)
    removals=[]
    for stem in ['wittlet-muse-glacier-square','wittlet-jester-glacier-square']:
        row=next(r for r in assets if r.asset.name=='JEH-IMG-20260914 '+stem)
        op('ad_group_asset').remove=row.ad_group_asset.resource_name;removals.append(MessageToDict(type(row).pb(row)))
    save('replaced-image-links.json',removals)
    for stem in ['options-square','options-landscape']:
        a=asset('AD_IMAGE');a.name='JEH-QOV-20260915 '+stem;a.image_asset.data=(OUT/(stem+'.jpg')).read_bytes()
    # Other products' prices must not be inherited by the new trading group.
    for row in ca:
        if row.campaign_asset.field_type.name=='PRICE':
            for key in ['PyRe','FilePerch','Wittlet']:
                x=op('ad_group_asset').create;x.ad_group=bykey[key];x.asset=row.asset.resource_name;x.field_type=c.enums.AssetFieldTypeEnum.PRICE;x.status=c.enums.AssetLinkStatusEnum.ENABLED
            op('campaign_asset').remove=row.campaign_asset.resource_name
    request=c.get_type('MutateGoogleAdsRequest');request.customer_id=CID;request.mutate_operations.extend(ops);request.partial_failure=False;request.validate_only=True
    svc=c.get_service('GoogleAdsService');svc.mutate(request=request);print('GOOGLE_VALIDATION_PASS',len(ops))
    if mode=='apply':
        request.validate_only=False;res=svc.mutate(request=request);save('mutation-receipt.json',MessageToDict(type(res).pb(res)));print('APPLIED_PAUSED')

if __name__=='__main__':
    try:main()
    except GoogleAdsException as e:
        data={'request_id':e.request_id,'errors':[{'code':str(x.error_code),'message':x.message,'location':str(x.location)} for x in e.failure.errors]};save('api-error.json',data);print(json.dumps(data));sys.exit(2)
