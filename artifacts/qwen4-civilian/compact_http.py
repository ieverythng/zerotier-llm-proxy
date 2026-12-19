"""Authenticated OpenAI Chat subset for the isolated Compact native owner."""

import base64
import binascii
import io
import json
import re
import select
import time
import unicodedata
import uuid
from dataclasses import dataclass

from PIL import Image, ImageOps

from balanced_http import (_Backend, _Handler, _TOKEN, _constant, _pairs,
                           ContextRefusal, InvalidRequest)
from compact_daily_vision import MAX_PNG_BYTES, f
from compact_http_tools import AGENT_MODEL, ToolOutputError, definitions, parse_output, replay_calls
from compact_publisher import publisher

MODEL = 'qwen4-compact-stock'
TARGET = 175000
CONTEXT = f.RUNGS[TARGET]
MAX_BODY = 2*1024*1024
_EFFORTS = {'none':False, 'off':False, 'minimal':True, 'low':True, 'medium':True,
            'high':True, 'xhigh':True, 'on':True}


def catalog():
    simple=dict(id=MODEL,object='model',owned_by='watson-local',created=0,
        contextWindow=CONTEXT,context_window=CONTEXT,max_input_tokens=TARGET,maxTokens=f.CAP,
        max_output_tokens=f.CAP,input=['text','image'],supports_reasoning=True,
        reasoning_modes=['off','on'],route='direct_native',streaming='buffered')
    return {'object':'list','data':[simple,dict(simple,id=AGENT_MODEL,supports_tools=True)]}


def _text(value,agent=False):
    if agent:
        try: value.encode('utf-8')
        except (AttributeError,UnicodeEncodeError): raise InvalidRequest(400,'Expected UTF-8 message text.') from None
        return value
    if (type(value) is not str or '<|' in value or '<think>' in value or '</think>' in value
            or any(c not in '\n\r\t' and unicodedata.category(c) in ('Cc','Cf','Cs') for c in value)):
        raise InvalidRequest(400,'Use plain text without reserved delimiters.')
    return value


def agent_image_bytes(url):
    # DSH supplies a request image, not an engine-ready raster. Decode inline
    # media only; the fixed worker raster preserves existing KV accounting.
    formats={'data:image/png;base64':'PNG','data:image/jpeg;base64':'JPEG','data:image/webp;base64':'WEBP'}
    try:
        header,encoded=url.split(',',1) if isinstance(url,str) else ('','')
        fmt=formats.get(header)
        if not fmt or len(encoded)>4*((1024*1024+2)//3): raise ValueError
        raw=base64.b64decode(encoded,validate=True)
        if len(raw)>1024*1024: raise ValueError
        with Image.open(io.BytesIO(raw),formats=[fmt]) as im:
            if im.width*im.height>4194304 or getattr(im,'n_frames',1)!=1: raise ValueError
            im=ImageOps.exif_transpose(im).convert('RGBA')
            im.thumbnail((128,128),Image.Resampling.LANCZOS)
            canvas=Image.new('RGB',(128,128),'white')
            canvas.paste(im,((128-im.width)//2,(128-im.height)//2),im.getchannel('A'))
            with io.BytesIO() as output:
                canvas.save(output,format='PNG');return output.getvalue()
    except (OSError,ValueError,TypeError,SyntaxError,EOFError,Image.DecompressionBombError):
        raise InvalidRequest(400,'Expected one decodable inline still PNG, JPEG or WebP within the request image budget.') from None


def png_bytes(url):
    prefix='data:image/png;base64,'
    if type(url) is not str or not url.startswith(prefix) or len(url)>len(prefix)+4*((MAX_PNG_BYTES+2)//3):
        raise InvalidRequest(400,'Only bounded inline PNG data is accepted.')
    try:
        raw=base64.b64decode(url[len(prefix):],validate=True)
        if len(raw)>MAX_PNG_BYTES: raise ValueError
        with Image.open(io.BytesIO(raw),formats=['PNG']) as image:
            if image.size!=(128,128) or image.n_frames!=1 or image.mode!='RGB' or 'transparency' in image.info:
                raise ValueError
            image.load()
            normalized=Image.frombytes('RGB',image.size,image.tobytes())
        with io.BytesIO() as output:
            normalized.save(output,format='PNG'); return output.getvalue()
    except (OSError,ValueError,binascii.Error,Image.DecompressionBombError):
        raise InvalidRequest(400,'Use one opaque RGB 128×128 PNG.') from None


@dataclass(frozen=True, repr=False)
class Chat:
    messages: list
    image: bytes | None
    cap: int
    thinking: bool
    stream: bool
    include_usage: bool
    model: str = MODEL
    tools: tuple = ()
    validators: dict | None = None
    choice: str = 'none'
    parallel: bool = True


def parse(raw):
    try: body=json.loads(raw.decode('utf-8'),object_pairs_hook=_pairs,parse_constant=_constant)
    except (ValueError,RecursionError): raise InvalidRequest(400,'Expected unique-key UTF-8 JSON.') from None
    allowed={'model','messages','stream','stream_options','max_tokens','max_completion_tokens','temperature',
             'reasoning_effort','enable_thinking','store','tools','tool_choice','parallel_tool_calls','watson_long_history'}
    if type(body) is not dict or set(body)-allowed:
        raise InvalidRequest(400,'Unsupported Chat options.')
    model=body.get('model')
    if model not in (MODEL,AGENT_MODEL): raise InvalidRequest(404,'Unknown Compact model.')
    agent=model==AGENT_MODEL
    if body.get('store',False) is not False: raise InvalidRequest(400,'Storage is not supported.')
    tools,validators,choice,parallel=(definitions(body) if agent else ([],{},'none',True))
    if not agent and (body.get('tools',[])!=[] or body.get('tool_choice','none')!='none' or 'parallel_tool_calls' in body):
        raise InvalidRequest(400,'This Compact model does not support tools.')
    temp=body.get('temperature',0)
    if type(temp) not in (int,float) or temp!=0: raise InvalidRequest(400,'Only stock temperature=0 is supported.')
    if 'max_tokens' in body and 'max_completion_tokens' in body:
        raise InvalidRequest(400,'Use a single output ceiling.')
    cap=body.get('max_completion_tokens',body.get('max_tokens',1024))
    if type(cap) is not int or not 1<=cap<=f.CAP: raise InvalidRequest(400,'Output ceiling must be 1–20000.')
    effort=body.get('reasoning_effort','off')
    if type(effort) is not str or effort not in _EFFORTS: raise InvalidRequest(400,'Unsupported reasoning effort.')
    thinking=body.get('enable_thinking',_EFFORTS[effort])
    if type(thinking) is not bool or ('reasoning_effort' in body and thinking!=_EFFORTS[effort]):
        raise InvalidRequest(400,'Conflicting reasoning settings.')
    stream=body.get('stream',False); options=body.get('stream_options',{})
    if (type(stream) is not bool or type(options) is not dict or set(options)-{'include_usage'}
            or type(options.get('include_usage',False)) is not bool or (options and not stream)):
        raise InvalidRequest(400,'Invalid streaming options.')
    source=body.get('messages')
    # Opt-in DSH agent envelope. More short messages, half the byte budget.
    # All roles, call/result pairs and rendered token limits still apply.
    long_history='watson_long_history' in body
    if (type(source) is not list or
            (long_history and not (agent and body['watson_long_history'] is True and
                                   257<=len(source)<=512 and len(raw)<=MAX_BODY//2)) or
            (not long_history and not 1<=len(source)<=256)):
        raise InvalidRequest(400,'Provide bounded conversation messages.')
    messages=[]; image=None; pending=[]; seen=set()
    for i,message in enumerate(source):
        if type(message) is not dict:
            raise InvalidRequest(400,'Invalid conversation message.')
        role=message.get('role'); content=message.get('content')
        keys={'role','content'}; calls=[]
        if agent and role=='assistant' and 'tool_calls' in message:
            keys.add('tool_calls'); calls=replay_calls(message['tool_calls'],validators,seen)
        if agent and role=='tool': keys.add('tool_call_id')
        if (set(message)!=keys and not (calls and set(message)==keys-{'content'})) or role not in ('system','developer','user','assistant','tool'):
            raise InvalidRequest(400,'Unsupported message role or fields.')
        if role=='tool':
            if not agent or message['tool_call_id'] not in pending:
                raise InvalidRequest(400,'Tool result does not match a pending call ID.')
            pending.remove(message['tool_call_id'])
        elif pending:
            raise InvalidRequest(400,'Complete all pending tool calls before another turn.')
        if calls: pending=[c['id'] for c in calls]
        if content is None and calls: normalized=None
        elif isinstance(content,str): normalized=_text(content,agent)
        elif type(content) is list and 1<=len(content)<=64:
            normalized=[]
            for part in content:
                if type(part) is dict and set(part)=={'type','text'} and part['type']=='text':
                    normalized.append({'type':'text','text':_text(part['text'],agent)})
                elif (type(part) is dict and set(part)=={'type','image_url'} and part['type']=='image_url'
                        and role=='user' and (agent or i==len(source)-1) and image is None):
                    obj=part['image_url']
                    if (type(obj) is not dict or set(obj)-{'url','detail'} or obj.get('detail','auto')!='auto'):
                        raise InvalidRequest(400,'Unsupported image option.')
                    image=(agent_image_bytes if agent else png_bytes)(obj.get('url')); normalized.append({'type':'image'})
                else: raise InvalidRequest(400,'Use text and at most one inline user PNG; the simple route requires it on the last message.')
        else: raise InvalidRequest(400,'Invalid message content.')
        # The template joins adjacent text parts; recheck delimiters after joining.
        if not agent and isinstance(normalized,list):
            _text(''.join(p['text'] for p in normalized if p['type']=='text'))
        if not normalized and not calls and role!='tool': raise InvalidRequest(400,'Empty message content is unsupported.')
        row={'role':role,'content':normalized}
        if calls: row['tool_calls']=calls
        if role=='tool': row['tool_call_id']=message['tool_call_id']
        messages.append(row)
    if pending or messages[-1]['role'] not in (('user','tool') if agent else ('user',)):
        raise InvalidRequest(400,'Conversation must end with user input or a complete tool result group.')
    return Chat(messages,image,cap,thinking,stream,options.get('include_usage',False),model,tuple(tools),validators,choice,parallel)


class AgentText(str):
    """In-process worker return only. Keep the token boundaries beside the display text."""
    def __new__(cls,text,ids):
        value=super().__new__(cls,text);value.native_ids=ids;return value


class ChatPrompt(f.VerbatimPrompt):
    def ids(self, content, thinking=False):
        messages=(content.messages if isinstance(content,Chat) else
                  content if isinstance(content,list) and content and 'role' in content[0]
                  else [{'role':'user','content':content}])
        tools=list(content.tools) if isinstance(content,Chat) and content.choice!='none' else []
        self.thinking=thinking
        self.agent=isinstance(content,Chat) and content.model==AGENT_MODEL
        if self.agent:
            return publisher().apply_chat_template(messages,tools=tools,add_generation_prompt=True,
                tokenize=True,enable_thinking=thinking,reasoning_effort='low' if thinking else 'off')
        rendered=self.template.render(messages=messages,tools=tools,enable_thinking=thinking,
                      reasoning_effort='low' if thinking else 'off',add_generation_prompt=True)
        return self.tokenizer.encode(rendered,add_special_tokens=False).ids

    def text(self, ids):
        text=self._display_text(ids)
        return AgentText(text,ids) if getattr(self,'agent',False) else text

    def _display_text(self, ids):
        # The pinned decoder treats delimiters as special, so split token IDs
        # before decoding or hidden reasoning will be merged into visible text.
        opening=self.tokenizer.token_to_id('<think>'); closing=self.tokenizer.token_to_id('</think>')
        if opening is None or closing is None: raise RuntimeError('Pinned thinking delimiters unavailable.')
        starts=[i for i,t in enumerate(ids) if t==opening]; ends=[i for i,t in enumerate(ids) if t==closing]
        if ends:
            ids=ids[ends[-1]+1:] if not starts or starts[-1]<ends[-1] else []
        elif self.thinking or starts:
            return ''
        if not getattr(self,'agent',False): return super().text(ids)
        markers={self.tokenizer.token_to_id(tag):tag for tag in ('<tool_call>','</tool_call>')}
        if None in markers: raise RuntimeError('Pinned tool delimiters unavailable.')
        chunks=[]; start=0
        for i,token in enumerate(ids):
            if token in markers:
                chunks.extend((self.tokenizer.decode(ids[start:i],skip_special_tokens=True),markers[token]));start=i+1
        chunks.append(self.tokenizer.decode(ids[start:],skip_special_tokens=True))
        return ''.join(chunks)


def agent_response_ids(ids,chat,finish):
    tok=publisher();control=tok.special_tokens
    # The native worker does not echo the reasoning prefill. Never expose an
    # unfinished reasoning block or recognize tool markup inside it.
    eos=control['<|im_end|>'];ids=ids[:ids.index(eos)] if eos in ids else ids
    op,cl=control['<think>'],control['</think>']
    last_open=max((i for i,t in enumerate(ids) if t==op),default=-1)
    last_close=max((i for i,t in enumerate(ids) if t==cl),default=-1)
    if last_open>last_close or (chat.thinking and last_close<0): return '',[]
    ids=ids[last_close+1:]
    opening,closing=control['<tool_call>'],control['</tool_call>']
    if opening not in ids: return tok.decode(ids),[]
    i=ids.index(opening);prefix=tok.decode(ids[:i]);calls=[]
    while i<len(ids):
        if ids[i]!=opening or closing not in ids[i+1:]: raise ToolOutputError('truncated' if finish!='stop' else 'frame_syntax')
        j=ids.index(closing,i+1)
        _,frame=parse_output(tok.decode(ids[i:j+1]),chat.validators or {},chat.choice,chat.parallel,finish)
        if len(frame)!=1: raise ToolOutputError('frame_syntax')
        calls.extend(frame)
        if len(calls)>(8 if chat.parallel else 1): raise ToolOutputError('call_limit')
        i=j+1;next_open=ids.index(opening,i) if opening in ids[i:] else len(ids)
        if tok.decode(ids[i:next_open]).strip(): raise ToolOutputError('frame_syntax')
        i=next_open
    return prefix,calls


def completion(result, chat, ident):
    total,out,reused=(result[k] for k in ('prompt_actual','completion','reused'))
    text=result['text']; calls=[]
    if chat.model==AGENT_MODEL:
        ids=text.native_ids if isinstance(text,AgentText) else result['agent_output_ids']
        text,calls=agent_response_ids(ids,chat,result['finish'])
    message=dict(role='assistant',content=text if text or not calls else None)
    if calls: message['tool_calls']=calls
    return dict(id=ident,object='chat.completion',created=int(time.time()),model=chat.model,
                choices=[dict(index=0,message=message,finish_reason='tool_calls' if calls else result['finish'])],
                usage=dict(prompt_tokens=total,completion_tokens=out,total_tokens=total+out,
                           prompt_tokens_details=dict(cached_tokens=reused)))


def sse(body, include_usage):
    """Buffered SSE framing for SDKs; no fabricated token timing or reasoning."""
    row=body['choices'][0]
    common={k:body[k] for k in ('id','created','model')}; common['object']='chat.completion.chunk'
    message=row['message']; delta={'role':'assistant'}
    if message['content'] is not None: delta['content']=message['content']
    if 'tool_calls' in message: delta['tool_calls']=[dict(call,index=i) for i,call in enumerate(message['tool_calls'])]
    for payload,finish in ((delta,None),({},row['finish_reason'])):
        yield common|{'choices':[dict(index=0,delta=payload,finish_reason=finish)]}
    if include_usage: yield common|{'choices':[],'usage':body['usage']}


class ClientGone(ContextRefusal):
    pass


class OwnerDraining(ContextRefusal):
    pass


class Handler(_Handler):
    server_version='WatsonCompact'

    def client_open(self):
        # A complete request may sit in the single-listener backlog after its
        # client has aborted. We serve only one request per connection. Never
        # consume or interpret subsequent data, and fail closed on probe errors.
        try:
            readable,_,failed=select.select([self.connection],[],[self.connection],0)
            return not readable and not failed
        except (OSError,ValueError):
            return False

    def do_GET(self):
        try:
            self._check('/v1/models')
            if self.headers.get_all('Content-Length') not in (None,['0']): raise InvalidRequest(400,'Unexpected GET body.')
        except InvalidRequest as exc: return self._reply(exc.status,error=str(exc))
        return self._reply(200,catalog())

    def do_POST(self):
        try:
            self._check('/v1/chat/completions')
            lengths=self.headers.get_all('Content-Length') or []
            if len(lengths)!=1 or not re.fullmatch(r'[0-9]{1,10}',lengths[0]): raise InvalidRequest(411,'One Content-Length is required.')
            length=int(lengths[0])
            if not 0<length<=MAX_BODY: raise InvalidRequest(413,'Request exceeds body bound.')
            if len(self.headers.get_all('Content-Type') or [])!=1 or self.headers.get_content_type()!='application/json':
                raise InvalidRequest(415,'Expected application/json.')
            raw=self.rfile.read(length)
            if len(raw)!=length or time.monotonic()>=self._read_deadline: raise InvalidRequest(408,'Request read deadline exceeded.')
            chat=parse(raw)
        except InvalidRequest as exc: return self._reply(exc.status,error=str(exc))
        except TimeoutError: return self._reply(408,error='Request read deadline exceeded.')
        finally: self._read_timer.cancel()
        if self.server.worker_failed or self.server.stopping(): return self._reply(503,error='Compact is unavailable or draining.')
        if not self.client_open():
            self.close_connection=True
            return
        ident='chatcmpl-'+uuid.uuid4().hex
        try:
            options={'client_open':self.client_open} if self.server.recheck_client else {}
            result=self.server.dispatch(chat,ident,**options)
            body=completion(result,chat,ident)
        except ClientGone:
            self.close_connection=True
            return
        except OwnerDraining: return self._reply(503,error='Compact is unavailable or draining.')
        except ContextRefusal: return self._reply(400,error='Use a supported Compact message layout within the verified token envelope.')
        except ToolOutputError as exc:
            allowed = {'partial_markup','truncated','tools_disabled','output_limit','frame_syntax','call_limit',
                       'unknown_tool','parameter_syntax','unsafe_argument','schema_mismatch'}
            reason = getattr(exc,'reason',None)
            if not isinstance(reason,str) or reason not in allowed: reason = 'unclassified'
            return self._reply(502,{'error':{'message':'Model returned an invalid tool call. No tool was dispatched.',
                                             'type':'server_error','code':'compact_tool_'+reason}})
        except Exception as exc:
            self.server.worker_failed=True
            return self._reply(504 if isinstance(exc,TimeoutError) else 503,error='Native result unverified; owner disabled.')
        if not chat.stream: return self._reply(200,body)
        self.close_connection=True
        self.connection.settimeout(5)
        encoded=b''.join(b'data: '+json.dumps(event,ensure_ascii=True,allow_nan=False).encode('ascii')+b'\n\n'
                         for event in sse(body,chat.include_usage))+b'data: [DONE]\n\n'
        self.send_response(200)
        self.send_header('Content-Type','text/event-stream')
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',str(len(encoded)))
        self.send_header('Connection','close'); self.end_headers(); self.wfile.write(encoded)


def create_frontend(dispatch,bearer,stopping,port=18441,*,recheck_client=False):
    if not isinstance(bearer,str) or not _TOKEN.fullmatch(bearer): raise ValueError('Valid local bearer required.')
    server=_Backend(('127.0.0.1',port),Handler)
    server.recheck_client=recheck_client
    server.bearer=('Bearer '+bearer).encode('ascii');server.dispatch=dispatch;server.stopping=stopping
    return server
