"""Rule-based WhatsApp auto reply: asks only for what the candidate has not sent yet (CV, salary, location)."""
import json, logging, os, re, threading, time, uuid
from datetime import datetime, timedelta, timezone
import requests

log=logging.getLogger('uvicorn.error')
_ctx={}; _timers={}; _lock=threading.Lock(); _run=threading.Lock()

FIELDS={  # key: (label, default wording)
 'cv':('CV','Your updated CV (PDF or Word)'),
 'salary':('Salary','Your expected salary'),
 'location':('Location','Your preferred job location'),
 'experience':('Experience','Your total work experience'),
 'qualification':('Qualification','Your highest qualification'),
 'notice':('Notice period','Your notice period / joining time')}
DEFAULTS={'enabled':True,
 'intro':'Thank you for your response.',
 'followup':'Thank you. We still need the following:',
 'thanks':'Thank you. We have received your details. Our recruitment team will review your profile and contact you shortly.',
 'signature':'- Space Consultant',
 'ask':['cv','salary','location'],
 'questions':{k:v[1] for k,v in FIELDS.items()}}
RE_EXTRA={
 'experience':re.compile(r'\d+(?:\.\d+)?\s*\+?\s*(?:years?|yrs?|months?)\b(?![^.]{0,15}notice)|fresher|experience\D{0,15}\d',re.I),
 'qualification':re.compile(r'\b(?:mbbs|md|ms|dnb|dm|mch|bds|mds|bams|bhms|dgo|dch|dmrd|b\.?sc|m\.?sc|gnm|b\.?pharm|d\.?pharm|mba|b\.?tech|graduate|diploma)\b',re.I),
 'notice':re.compile(r'notice|immediate(?:ly)?|join\w*\s+(?:in|within|after)\b|\d+\s*days?\b',re.I)}

def config(saved):
    """HR's own settings on top of the defaults."""
    cfg=dict(DEFAULTS); saved=saved or {}
    for k in ('intro','followup','thanks','signature'):
        if str(saved.get(k) or '').strip(): cfg[k]=str(saved[k]).strip()[:600]
    if 'enabled' in saved: cfg['enabled']=bool(saved['enabled'])
    if 'ask' in saved: cfg['ask']=[k for k in FIELDS if k in saved['ask']]
    q=saved.get('questions') or {}
    cfg['questions']={k:(str(q.get(k) or '').strip()[:300] or v[1]) for k,v in FIELDS.items()}
    return cfg

CITIES=('delhi|ncr|noida|gurgaon|gurugram|ghaziabad|faridabad|mumbai|pune|nagpur|nashik|thane|bangalore|bengaluru|mysore|mangalore|'
 'hyderabad|secunderabad|vizag|visakhapatnam|vijayawada|chennai|coimbatore|madurai|trichy|kochi|cochin|trivandrum|calicut|kolkata|'
 'siliguri|durgapur|ahmedabad|surat|vadodara|rajkot|jaipur|jodhpur|udaipur|kota|lucknow|kanpur|agra|varanasi|meerut|bareilly|'
 'gorakhpur|prayagraj|allahabad|aligarh|moradabad|patna|muzaffarpur|ranchi|jamshedpur|bhopal|indore|gwalior|jabalpur|raipur|'
 'bilaspur|bhubaneswar|cuttack|guwahati|chandigarh|mohali|ludhiana|amritsar|jalandhar|dehradun|haridwar|rishikesh|shimla|jammu|'
 'srinagar|goa|uttar pradesh|haryana|punjab|rajasthan|gujarat|maharashtra|karnataka|kerala|tamil ?nadu|telangana|andhra|bihar|'
 'jharkhand|odisha|west bengal|assam|madhya pradesh|chhattisgarh|uttarakhand|himachal|pan ?india|anywhere|any location|any city')
RE_CITY=re.compile(r'\b(?:%s)\b'%CITIES,re.I)
RE_SALARY=re.compile(r'(\d+(?:\.\d+)?\s*(?:lpa|lakhs?|lacs?|l\b|k\b|thousand|per month|/ ?month|pm\b|per annum|cr\b))|((?:salary|ctc|package|expect\w*)\D{0,20}\d)|((?:₹|\brs\.?|\binr)\s*\d)|negotiable|as per (?:industry|norms|market)',re.I)
RE_STOP=re.compile(r'not interested|no longer (?:looking|interested)|\bstop\b|unsubscribe|don.?t (?:message|msg|contact)|interest(?:ed)? n(?:ahi|hi)|nahi chahiye|nhi chahiye',re.I)
RE_QUESTION=re.compile(r'\?|\b(?:which hospital|what is|how much|kitn[ai]|kaha|kahan|details|jd|job description|kya)\b',re.I)
RE_ACK=re.compile(r'^\W*(?:ok(?:ay)?|k|yes|yeah|no|sure|hi+|hello|hey|thanks?|thank you|ji|haa?n|interested|sir|madam|ok sir|sending|will send)\W*$',re.I)
RE_CVLINK=re.compile(r'(drive\.google|docs\.google|dropbox|1drv\.ms)',re.I)

def found_details(texts_types, asked):
    """texts_types: [(message_type, content)] of the candidate's messages."""
    got={}
    for mtype,text in texts_types:
        t=(text or '').strip(); kind=str(mtype or '').upper()
        is_file=kind in ('DOCUMENT','FILE','IMAGE') or t.startswith('📄')
        if is_file or RE_CVLINK.search(t): got['cv']='received'
        if t.startswith('[') or t.startswith('📄'): continue
        if RE_SALARY.search(t): got['salary']=t[:200]
        elif 'salary' in asked and (re.search(r'(?<!\d)(?!(?:19|20)\d\d(?!\d))(?:\d{4,7}|\d{1,3}(?:,\d{2,3})+)(?!\d)',t) or re.fullmatch(r'\D{0,6}\d{1,3}(?:\.\d+)?\D{0,6}',t)): got['salary']=t[:200]
        if RE_CITY.search(t) or re.search(r'location\s*[:\-]',t,re.I): got['location']=t[:200]
        elif asked==['location'] and 2<len(t)<40 and not re.search(r'\d',t) and not RE_ACK.match(t) and not RE_QUESTION.search(t): got['location']=t
        for key,rx in RE_EXTRA.items():
            if rx.search(t) or (asked==[key] and len(t)<80 and not RE_ACK.match(t) and not RE_QUESTION.search(t)): got[key]=t[:200]
    return got

def decide(msgs, state, name='', cfg=None):
    """Return (reply_text or None, new_state). Pure function, so it is easy to test."""
    cfg=cfg or config(None)
    st=dict(state); asked=st.get('asked') or []
    if st.get('stopped') or st.get('done'): return None,st
    new=[m for m in msgs if m[0]>st.get('last_id',0)]
    if not new: return None,st
    st['last_id']=max(m[0] for m in new)
    newest=' '.join(m[2] or '' for m in new)
    hello='Dear Doctor' if re.match(r'\s*dr\b',name or '',re.I) else ('Dear %s'%name.strip() if re.search('[A-Za-z]',name or '') else 'Hello')
    if RE_STOP.search(newest):
        st['stopped']=True
        return 'Thank you for letting us know. We will not send further automated messages. Wishing you all the best.\n'+cfg['signature'],st
    got=found_details([(m[1],m[2]) for m in msgs],asked)
    missing=[k for k in cfg['ask'] if k not in got]
    question=bool(RE_QUESTION.search(newest)) and not st.get('told_hr')
    note=''
    if question:
        st['told_hr']=True; note='Our recruitment team will share the job details with you shortly.\n\n'
    if not missing:
        st['done']=True; st['got']=got
        return f"{hello},\n\n{note}{cfg['thanks']}\n{cfg['signature']}",st
    if missing==asked and not question: return None,st      # nothing new: do not repeat the same question
    if st.get('count',0)>=3: return None,st                 # at most 3 automated messages
    lines='\n'.join('%d. %s'%(i,cfg['questions'][k]) for i,k in enumerate(missing,1))
    intro=cfg['intro'] if not asked else cfg['followup']
    st['asked']=missing; st['count']=st.get('count',0)+1
    return f"{hello},\n\n{note}{intro}\nKindly share:\n{lines}\n\n{cfg['signature']}",st

def init(**kw): _ctx.update(kw)

def schedule(phone):
    """Call after an incoming message. Waits for the candidate to finish sending, then replies once."""
    if os.getenv('AUTO_REPLY','').strip().lower()!='on': return
    digits=re.sub(r'\D','',str(phone or ''))
    if len(digits)<10: return
    delay=float(os.getenv('AUTO_REPLY_DELAY_SECONDS','45') or 45)
    with _lock:
        old=_timers.pop(digits[-10:],None)
        if old: old.cancel()
        t=threading.Timer(delay,_process,args=(digits,)); t.daemon=True; _timers[digits[-10:]]=t; t.start()

def _when(v):
    try: return datetime.strptime(str(v)[:19].replace('T',' '),'%Y-%m-%d %H:%M:%S').replace(tzinfo=timezone.utc)
    except ValueError: return None

def _process(digits):
    with _run:
        c=None
        try:
            c=_ctx['db'](); last10=digits[-10:]
            owner=_ctx['owner'](c,last10)
            if not owner and os.getenv('AUTO_REPLY_ALL','').strip().lower()!='on': return
            uid=owner['user_id'] if owner else 0
            cfg=config(json.loads(_ctx['kv_get'](c,'arcfg:%s'%uid) or '{}'))
            if not cfg['enabled'] or not cfg['ask']: return
            key='bot:'+last10
            state=json.loads(_ctx['kv_get'](c,key) or '{}')
            if state and time.time()-state.get('ts',0)>15*86400: state={'last_id':state.get('last_id',0),'stopped':state.get('stopped',False)}
            rows=c.execute("SELECT id,direction,message_type,content,provider_message_id,created_at FROM chat_messages WHERE phone LIKE ? ORDER BY id",('%'+last10,)).fetchall()
            # If an HR person replied by hand in the last 24 hours, stay quiet.
            since=datetime.now(timezone.utc)-timedelta(hours=24); ours=set(state.get('ids') or [])
            for r in rows:
                if r['direction']=='OUT' and str(r['message_type']).upper()=='TEXT' and r['provider_message_id'] not in ours and (_when(r['created_at']) or since)>since: return
            msgs=[(r['id'],r['message_type'],r['content']) for r in rows if r['direction']=='IN']
            name=(owner['candidate_name'] if owner else '') or ''
            text,state=decide(msgs,state,name,cfg)
            state['ts']=time.time()
            if text:
                sent_id=_send(digits,text)
                if not sent_id: return
                state['ids']=(ours and list(ours) or [])+[sent_id]
                c.execute("INSERT INTO chat_messages(user_id,phone,candidate_name,direction,message_type,content,media_url,provider_message_id) VALUES(?,?,?,?,?,?,?,?)",
                          (owner['user_id'] if owner else None,digits,name,'OUT','TEXT',text,'',sent_id))
                if state.get('done') and owner:
                    g=state.get('got') or {}
                    c.execute("INSERT INTO internal_notes(user_id,phone,note) VALUES(?,?,?)",
                              (owner['user_id'],digits,'Auto reply collected -> '+' | '.join('%s: %s'%(FIELDS[k][0],g.get(k,'')) for k in cfg['ask'])))
            _ctx['kv_set'](c,key,json.dumps(state))
            c.commit()
        except Exception:
            log.exception('Auto reply failed for number ending %s',digits[-4:])
        finally:
            if c: c.close()

def _send(digits,text):
    api=os.getenv('DOUBLETICK_API_KEY','').strip()
    sender=re.sub(r'\D','',os.getenv('DOUBLETICK_SENDER_NUMBER') or os.getenv('DOUBLETICK_WABA_NUMBER') or '')
    if not api or not sender: log.warning('Auto reply: DoubleTick key or sender number missing'); return ''
    if len(digits)==10: digits='91'+digits
    mid=str(uuid.uuid4())
    r=requests.post('https://public.doubletick.io/whatsapp/message/text',timeout=30,
        headers={'Authorization':api,'Content-Type':'application/json','Accept':'application/json'},
        json={'to':'+'+digits,'from':'+'+sender,'messageId':mid,'content':{'text':text}})
    if r.status_code not in (200,201,202): log.warning('Auto reply rejected: %s %s',r.status_code,r.text[:300]); return ''
    return mid
