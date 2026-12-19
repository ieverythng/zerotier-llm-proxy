"""Bounded OpenAI/native tool translation. Never dispatches a tool."""
import json
import re
import uuid

from balanced_http import InvalidRequest, _constant, _pairs

AGENT_MODEL = 'qwen4-compact-agent'
NAME = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}')
CALL_ID = re.compile(r'[A-Za-z0-9_-]{1,128}')
MARKUP = re.compile(r'</?(?:tool_call|function|parameter|tools)(?=[\s=>/]|$)', re.I)
_PARTIAL = re.compile(r'</?(?:tool_|tool_c|tool_ca|tool_cal|func|funct|functi|functio|param|parame|paramet|paramete)$', re.I)
_FRAME = re.compile(r'<tool_call>\n<function=([A-Za-z0-9_.-]{1,64})>\n')
_PARAM = re.compile(r'<parameter=([A-Za-z0-9_.-]{1,64})>\n')
MAX_ARGS = 32768


class ToolOutputError(ValueError):
    """An answer could not be represented safely as native tool calls."""

    REASONS = frozenset({'partial_markup','truncated','tools_disabled','output_limit',
                         'frame_syntax','call_limit','unknown_tool','parameter_syntax',
                         'unsafe_argument','schema_mismatch'})

    def __init__(self, reason='frame_syntax'):
        self.reason = reason if isinstance(reason,str) and reason in self.REASONS else 'frame_syntax'
        super().__init__(self.reason)


def _bad():
    raise InvalidRequest(400,'Unsupported or inconsistent function tools or replay.')


def _json(raw):
    return json.loads(raw, object_pairs_hook=_pairs, parse_constant=_constant)


def _safe_text(text):
    return (isinstance(text,str) and not MARKUP.search(text) and '<|' not in text
            and '<think>' not in text and '</think>' not in text
            and not any(ord(c)<32 and c not in '\t\r\n' or 0xD800<=ord(c)<=0xDFFF for c in text))


def _structure(value, *, level=0, counter=None):
    if counter is None: counter=[0]
    counter[0]+=1
    if level>12 or counter[0]>2048: _bad()
    if isinstance(value,dict):
        for k,v in value.items():
            if not _safe_text(k): _bad()
            _structure(v,level=level+1,counter=counter)
    elif isinstance(value,list):
        for v in value: _structure(v,level=level+1,counter=counter)
    elif isinstance(value,str) and not _safe_text(value): _bad()
    elif isinstance(value,float) and not -1e308<=value<=1e308: _bad()


# Draft 2020-12 positions in which a child is itself a schema. Property
# names and literal values are data, not keywords. No dialect switching.
_SCHEMA_MAPS = ('properties', 'dependentSchemas')
_SCHEMA_ARRAYS = ('allOf', 'anyOf', 'oneOf', 'prefixItems')
_SCHEMA_SINGLE = ('additionalProperties', 'unevaluatedProperties', 'propertyNames',
                  'items', 'contains', 'unevaluatedItems', 'not', 'if', 'then', 'else', 'contentSchema')


def _schema_guard(schema):
    if type(schema) is not dict:
        return  # check_schema validates shape before the schema can be used.
    if any(k.startswith('$') or k in ('pattern','patternProperties','format') for k in schema):
        raise InvalidRequest(400,'Regex, format, references and alternate schema dialects are unsupported.')
    for key in _SCHEMA_MAPS:
        children=schema.get(key)
        if isinstance(children,dict):
            for child in children.values(): _schema_guard(child)
    for key in _SCHEMA_ARRAYS:
        children=schema.get(key)
        if isinstance(children,list):
            for child in children: _schema_guard(child)
    for key in _SCHEMA_SINGLE:
        if key in schema: _schema_guard(schema[key])


def definitions(body):
    raw=body.get('tools',[])
    choice=body.get('tool_choice','auto' if raw else 'none')
    parallel=body.get('parallel_tool_calls',True)
    if type(raw) is not list or len(raw)>128 or choice not in ('auto','none') or type(parallel) is not bool:
        _bad()
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import SchemaError
    from referencing import Registry
    validators={}
    for tool in raw:
        if type(tool) is not dict or set(tool)!={'type','function'} or tool['type']!='function': _bad()
        fun=tool['function']
        if (type(fun) is not dict or set(fun)-{'name','description','parameters','strict'}
                or type(fun.get('name')) is not str or not NAME.fullmatch(fun['name']) or fun['name'] in validators
                or not _safe_text(fun.get('description','')) or type(fun.get('strict',False)) is not bool): _bad()
        schema=fun.get('parameters')
        if type(schema) is not dict or schema.get('type')!='object': _bad()
        _structure(schema)
        if len(json.dumps(schema,ensure_ascii=True))>65536: _bad()
        validator=None
        if fun.get('strict'):
            _schema_guard(schema)
            try: Draft202012Validator.check_schema(schema)
            except SchemaError: _bad()
            validator=Draft202012Validator(schema,registry=Registry())
        # For ordinary declarations the schema is data for the publisher template
        # and a type hint for its unquoted parameter syntax, not execution policy.
        validators[fun['name']]=(schema,validator)
    return raw, validators, choice,parallel


def replay_calls(raw, validators, seen):
    if type(raw) is not list or not 1<=len(raw)<=8: _bad()
    calls=[]
    for item in raw:
        if type(item) is not dict or set(item)!={'id','type','function'} or item['type']!='function': _bad()
        cid=item['id']; fun=item['function']
        if (type(cid) is not str or not CALL_ID.fullmatch(cid) or cid in seen or type(fun) is not dict
                or set(fun)!={'name','arguments'} or type(fun['name']) is not str or not NAME.fullmatch(fun['name'])
                or type(fun['arguments']) is not str or len(fun['arguments'])>MAX_ARGS): _bad()
        try: args=_json(fun['arguments'])
        except (ValueError,RecursionError): _bad()
        if type(args) is not dict or any(not NAME.fullmatch(k) for k in args): _bad()
        _structure(args)
        # Historical tool definitions can differ from the current offered set.
        # Preserve the historical argument object, without substituting defaults.
        seen.add(cid)
        calls.append({'id':cid,'type':'function','function':{'name':fun['name'],'arguments':args}})
    return calls


def _arguments(values, declaration):
    schema,validator=declaration
    properties=schema.get('properties')
    parsed={}
    for key, raw in values.items():
        if not _safe_text(raw) or len(raw)>MAX_ARGS: raise ToolOutputError('unsafe_argument')
        spec=properties.get(key,schema.get('additionalProperties')) if isinstance(properties,dict) else schema.get('additionalProperties')
        try: value=_json(raw)
        except (ValueError,RecursionError): value=raw
        # Native syntax emits strings without JSON quotes. Resolve unambiguous
        # string fields as literal text, including numeric-looking strings.
        if isinstance(spec,dict) and spec.get('type')=='string': value=raw
        parsed[key]=value
    try: _structure(parsed)
    except InvalidRequest: raise ToolOutputError('unsafe_argument') from None
    try:
        valid=validator is None or validator.is_valid(parsed)
    except (ValueError,TypeError,ArithmeticError,RecursionError):
        raise ToolOutputError('schema_mismatch') from None
    if not valid: raise ToolOutputError('schema_mismatch')
    return json.dumps(parsed,ensure_ascii=True,allow_nan=False,separators=(',',':'))


def parse_output(text, validators, choice, parallel, finish):
    """Accept only complete native frames following optional plain prose."""
    marker=MARKUP.search(text)
    if marker is None:
        if _PARTIAL.search(text.rstrip()): raise ToolOutputError('partial_markup')
        return text,[]
    if finish!='stop': raise ToolOutputError('truncated')
    if choice=='none' or not validators: raise ToolOutputError('tools_disabled')
    if len(text)>256*1024: raise ToolOutputError('output_limit')
    prefix=text[:marker.start()]; position=marker.start(); calls=[]
    while position<len(text):
        match=_FRAME.match(text,position)
        if match is None: raise ToolOutputError('frame_syntax')
        if len(calls)>=(8 if parallel else 1): raise ToolOutputError('call_limit')
        name=match[1]; validator=validators.get(name)
        if validator is None:
            if all(check is not None for _,check in validators.values()): raise ToolOutputError('unknown_tool')
            # With no declaration there is no type information. Keep native field
            # text literal; only the caller's executor may resolve the name.
            validator=({'additionalProperties':{'type':'string'}},None)
        position=match.end(); params={}
        while item:=_PARAM.match(text,position):
            key=item[1]; start=item.end(); stop=text.find('\n</parameter>\n',start)
            if stop<0 or key in params or len(params)>=64: raise ToolOutputError('parameter_syntax')
            params[key]=text[start:stop]; position=stop+len('\n</parameter>\n')
        end='</function>\n</tool_call>'
        if not text.startswith(end,position): raise ToolOutputError('frame_syntax')
        calls.append(dict(id='call_'+uuid.uuid4().hex,type='function',
                          function=dict(name=name,arguments=_arguments(params,validator))))
        position+=len(end)
        while position<len(text) and text[position] in ' \t\r\n': position+=1
    return prefix,calls
