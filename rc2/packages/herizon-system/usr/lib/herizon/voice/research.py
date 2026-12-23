"""One bounded query per explicit submission. Results are data, never commands."""
from http.client import HTTPSConnection
from contextlib import closing
from urllib.parse import urlencode, quote
import json,re,sys
from pathlib import Path
if __name__=="__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parent))
import public_search

class Limited(Exception):
    pass

def lookup(text,provider,enabled=False):
    if enabled is not True:
        raise PermissionError("Research is off")
    from haven_guard import private_outbound as sensitive
    from haven_precautions import caution
    if sensitive(text) or caution(text):raise PermissionError("Sensitive information blocked")
    query=" ".join(text.split())
    if not 2<=len(query)<=300:
        raise ValueError("Invalid query length")
    if provider=="Wiby":
        try:
            return public_search.search_public(query,4)
        except public_search.PublicSearchError as exc:
            if "429" in str(exc):
                raise Limited from exc
            raise
    if provider!="Wikipedia":
        raise ValueError("Unknown research source")
    params=dict(action="query",generator="search",gsrsearch=query,gsrlimit=3,
                prop="extracts",exintro=1,explaintext=1,exchars=530,exlimit=3,
                format="json",formatversion=2,redirects=1)
    with closing(HTTPSConnection("en.wikipedia.org",timeout=6)) as conn:
        conn.request("GET","/w/api.php?"+urlencode(params),headers={
            "User-Agent":"HerizonVoice/1.0 (https://jehorizon.com/herizon-linux/)",
            "Accept":"application/json"})
        with conn.getresponse() as response:
            if response.status==429:
                raise Limited
            if response.status!=200:
                raise ValueError("Lookup unavailable")
            raw=response.read(262145)
    if len(raw)>262144:
        raise ValueError("Large response")
    data=json.loads(raw)
    if 'error' in data:
        raise ValueError("Lookup unavailable")
    rows=[]
    for page in sorted(data.get("query",{}).get("pages",[]),key=lambda p:p.get("index",999))[:3]:
        title=public_search._text(page.get("title"),160)
        snippet=public_search._text(page.get("extract"),540)
        if title and snippet:
            rows.append(dict(title=title,snippet=snippet,url="https://en.wikipedia.org/wiki/"+quote(title.replace(" ","_"),safe="")))
    return rows

if __name__=="__main__":
    try:
        request=json.loads(sys.stdin.buffer.read(4096))
        print(json.dumps(lookup(**request)))
    except Limited:
        sys.exit(29)
    except Exception:
        sys.exit(1)
