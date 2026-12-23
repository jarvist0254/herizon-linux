"""GitHub public releases. No credentials, shell, repository code or automatic execution."""
import hashlib,json,os,re,signal,subprocess,sys,tempfile,urllib.parse as url,urllib.request as http
from pathlib import Path
REPO=r'[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[a-zA-Z0-9_.-]{1,100}'
FILE=r'[a-zA-Z0-9][a-zA-Z0-9._+~-]{0,180}'
LIMIT=1024**3
def require(ok,reason):
    if not ok:raise ValueError(reason)
def valid_repo(repo):
    require(re.fullmatch(REPO,repo) and repo.split('/')[1] not in ('.','..'),'Enter owner/repository.')
    return repo
class Redirect(http.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        dest=url.urlsplit(newurl)
        require(dest.scheme=='https' and dest.netloc in ('api.github.com','github.com','release-assets.githubusercontent.com','objects.githubusercontent.com'),'Unexpected download host.')
        return super().redirect_request(req,fp,code,msg,headers,newurl)
def get(address):
    req=http.Request(address,headers={'User-Agent':'Herizon-Linux-Releases/1','Accept':'application/vnd.github+json' if address.startswith('https://api.') else 'application/octet-stream'})
    return http.build_opener(Redirect()).open(req,timeout=25)
def api(path):
    with get('https://api.github.com/'+path) as f:
        data=f.read(4194305)
        require(len(data)<=4194304,'Response too large.')
        return json.loads(data)
def search(query):
    query=query.strip()
    require(0<len(query)<=140,'Enter a project name.')
    if re.fullmatch(REPO,query):
        records=[api('repos/'+valid_repo(query))]
    else:
        records=api('search/repositories?'+url.urlencode(dict(q=query,per_page=12)))['items']
    return [[valid_repo(r['full_name']),r['stargazers_count']] for r in records]
def releases(repo):
    response=api('repos/'+valid_repo(repo)+'/releases/latest')
    rows=[]
    for a in response['assets']:
        name=a['name']
        if not re.fullmatch(FILE,name) or not 0<a['size']<=LIMIT:continue
        path=url.urlsplit(a['browser_download_url'])
        if path.scheme!='https' or path.netloc!='github.com' or not path.path.startswith('/'+repo+'/releases/download/') or url.unquote(path.path.split('/')[-1])!=name:continue
        digest=a.get('digest') or ''
        if not re.fullmatch('sha256:[0-9a-f]{64}',digest):continue
        rows.append(dict(name=name,size=a['size'],digest=digest[7:],url=path.geturl(),repo=repo))
    return sorted(rows,key=lambda a:(not a['name'].endswith('.deb'),not any(x in a['name'] for x in ['amd64','x86_64']),a['name']))
def inspect(path):
    def field(key):
        return subprocess.check_output(['/usr/bin/dpkg-deb','-f',str(path),key],stderr=subprocess.DEVNULL,timeout=15,text=True).strip()
    name,arch,version=map(field,['Package','Architecture','Version'])
    require(re.fullmatch('[a-z0-9][a-z0-9+.-]+',name) and re.fullmatch('[a-zA-Z0-9:.+~-]+',version),'Invalid package metadata.')
    return [name,arch,version]
def download(asset,folder):
    require(asset in releases(asset['repo']),'Release changed. Refresh the asset list.')
    dest=folder/asset['name']
    require(not os.path.lexists(dest),'File already exists. Choose another folder.')
    h=hashlib.sha256()
    n=0
    with get(asset['url']) as response,tempfile.NamedTemporaryFile(prefix='.herizon-',suffix='.part',dir=folder) as tmp:
        while data:=response.read(262144):
            n+=len(data)
            require(n<=asset['size'],'Asset size changed.')
            h.update(data)
            tmp.write(data)
        require(n==asset['size'] and h.hexdigest()==asset['digest'],'Download verification failed.')
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name,dest)
    return dict(path=str(dest),package=inspect(dest) if dest.suffix=='.deb' else None)
if __name__=='__main__':
    # Let the temporary file context close and unlink on a user cancellation.
    signal.signal(signal.SIGTERM,lambda *_:sys.exit(130))
    try:
        op,arg=json.load(sys.stdin)
        if op=='search':result=search(arg)
        elif op=='assets':result=releases(arg)
        elif op=='download':result=download(arg[0],Path(arg[1]))
        else:raise ValueError('Unknown operation.')
        print(json.dumps(dict(result=result)))
    except Exception as exc:
        reason=str(exc) if type(exc)==ValueError else 'Check the network, available space and repository name.'
        if getattr(exc,'code',0) in (403,429):reason='GitHub request limit reached. Try again later.'
        if getattr(exc,'code',0)==404:reason='No public project or published release found.'
        print(json.dumps(dict(error=reason)))
