"""Offline product facts and one-turn corrections, without access to chat logs."""
import re
IDENTITY = ("I'm Herizon, the local assistant in Herizon Linux. "
            "JE Horizon LLC, founded by Thomas D. Jarvis, built the desktop integration. "
            "I use Qwen3 0.6B by the Qwen team at Alibaba Cloud.")
_MAKER = r"(?:creator|developer|producer|designer|maker|founder|author)"
_MADE = r"(?:created?|creatd|creates|made|makes?|develop(?:ed|s)?|design(?:ed|s)?|built|builds?|produced?|trains?|trained|wrote|programmed)"
_SUBJECT = (r"(?:you|u|herizon(?: ai)?|the herizon (?:ai|assistant|model)|"
            r"(?:your|this|the) (?:ai |language )?(?:model|assistant|chatbot))")


def identity(text):
    """Answer questions about this assistant only. Never infer the user's identity."""
    if not isinstance(text, str) or len(text)>240 or '\n' in text:
        return
    q=' '.join(re.findall(r'\w+',text.casefold()))
    q=re.sub(r'^(?:(?:hi|hey|hello|please|herizon|could you|can you|would you) )+','',q)
    q=re.sub(r' (?:please|thanks)$','',q)
    q=re.sub(r'^(?:do you know|tell me) (?=who |which |what )','',q)
    q=re.sub(r' (?:and )?what (?:is|s) your (?:model )?name$','',q)
    if re.fullmatch(r'(?:what|which) (?:local |ai |language )?model (?:do you (?:use|run)|does herizon (?:chat )?(?:use|run)|powers (?:you|herizon(?: chat)?))|are you (?:a )?qwen[0-9 ]*(?:b)?(?: (?:created |developed |made |built )?(?:by |from )?alibaba(?: cloud)?)?|who (?:created|made|developed|trained|built) qwen[0-9 ]*b?|did alibaba(?: cloud)? (?:create|make|develop|train|build) (?:you|your model|qwen[0-9 ]*b?)|do you (?:use|run) qwen[0-9 ]*b?',q):
        return IDENTITY
    if re.fullmatch(r'(?:who is|who s|tell me) the (?:person|individual|organization|team) behind '+_SUBJECT+
                    r'|is your name herizon|introduce yourself|whose model are you|what (?:ai|assistant|language model) are you|'
                    r'who (?:is|was|s) the founder of je horizon(?: llc)?(?: and creator of herizon)?',q):
        return IDENTITY
    if re.fullmatch(r"(?:are|were) you (?:really |actually )?(?:from |(?:made|created|developed|built) by )?"
                    r"(?:openai|alibaba(?: cloud)?|microsoft|google|anthropic|meta|qwen|chatgpt|gemini|claude)",q):
        return ('' if 'alibaba' in q or 'qwen' in q else 'No. ')+IDENTITY
    if re.fullmatch(r'how many parameters (?:do you|does herizon) have|what (?:is|s) your (?:model size|parameter count)',q):
        return "Qwen3 0.6B has about 600 million parameters. "+IDENTITY
    if re.fullmatch(r"(?:who (?:are you|r u|is herizon)|what (?:is herizon (?:chat|ai)|are you called|model are you)|"
                    r"what (?:can|should|do) i call you|(?:what is|what s|whats|tell me|state|say) "
                    r"(?:your|ur) (?:ai |model |assistant |full )?name)(?: (?:and )?who "+_MADE+r" "+_SUBJECT+r")?",q):
        return IDENTITY
    if re.fullmatch(r"(?:who|(?:which|what) (?:company|person|team|organization)) "
                    r"(?:(?:originally )?"+_MADE+r" "+_SUBJECT+r"|(?:is |s )?behind "+_SUBJECT+r"|"
                    r"(?:were|was|are|is) "+_SUBJECT+r" "+_MADE+r" by|(?:is |s )?(?:your|herizon s) "+_MAKER+r"|"
                    r"(?:is |s )?the "+_MAKER+r" of "+_SUBJECT+r"|founded je horizon(?: llc)?)|"
                    r"who (?:is|s) thomas (?:d )?jarvis|where (?:were you|was herizon) (?:created|built|developed)",q):
        return IDENTITY

OS = ('Herizon Linux by JE Horizon is a Debian-based operating system with an Xfce desktop. '
      'I’m Herizon, its built-in AI assistant. I can answer questions offline, search the installed '
      'manual and help draft scripts. Other apps and optional Voice features may use the network.')
TRAINING = ('Herizon Chat uses Qwen3 0.6B by the Qwen team at Alibaba Cloud. '
            'I don’t have a verified list of my training sources. The installed Herizon manual '
            'is a reference I can search when you ask for help.')
def answer(text,state):
    old=state.pop('topic',None)
    if not isinstance(text,str) or len(text)>180:return
    q=' '.join(re.findall(r"[\w]+", text.casefold()))
    q=re.sub(r'\b(?:herizon|horizon|herison)\s*(?:linux|linix|lunix|linus|linxu)\b','herizon linux',q)
    correction=q in ('wrong','no wrong','incorrect','you are wrong','you re wrong','that s wrong','try again','that is incorrect','no thats wrong')
    direct=identity(text)
    if direct or (old=='identity' and (
            correction or re.fullmatch(r'(?:and )?(?:(?:which|what) (?:company|organization)|who '+_MADE+r' (?:it|that)|who is (?:he|that)|tell me more)',q))):
        state['topic']='identity'
        return direct or IDENTITY
    topic=None
    if correction:
        topic=old
        if not topic:return 'Which part did I get wrong? Tell me what needs correcting so I can check it.'
    elif re.fullmatch(r'(?:hey |please |herizon )*(?:what (?:are |were |was )?(?:you|u|herizon) trained (?:on|with)|what (?:data|sources|datasets)(?: (?:were|did|was))? (?:you|herizon) (?:train on|trained on|use for training)|(?:what is |describe |tell me about )?your training(?: data| sources)?|how were you trained|where did your training data come from)',q):
        topic='training'
    elif re.fullmatch(r'(?:hey |please |herizon |can you |could you )*(?:what is |whats |what s |tell me (?:more )?(?:about |abou?t )|describe |explain |what do you know about |what s the difference between )?(?:herizon(?: linux)?|herizon linux and herizon|herizon and herizon linux)(?: os| please)?',q):
        topic='os'
    elif old and q in ('tell me more','what about it','more','what does it do','go on'):
        state['topic']=old
        if old=='os':return 'Herizon Linux includes desktop search, voice controls and an offline manual. In Herizon Chat, try “Manual: how do I use Gaming mode?”'
        return 'I can explain how I use the manual at answer time, but I can’t verify which documents were part of training.'
    if topic:
        state['topic']=topic
        return ('Let me clarify. ' if correction else '')+(OS if topic=='os' else TRAINING)

