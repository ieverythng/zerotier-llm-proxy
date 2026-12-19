"""Pinned native serialization. Never return private reasoning to clients."""

from .poly_profile import STORE, PINS


def need(ok, message):
    if not ok:
        raise ValueError(message)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


from tokenizers import Tokenizer
from jinja2.sandbox import ImmutableSandboxedEnvironment
import json, copy, hashlib


def fail(message):
    raise ValueError("invalid native template input")


class Codec:
    def __init__(self):
        p = STORE / "sq"
        template = p / "chat_template.jinja"
        vocab = p / "tokenizer.json"
        need(
            sha(vocab) == PINS[vocab] and sha(template) == PINS[template],
            "unverified tokenizer",
        )
        self.tk = Tokenizer.from_file(str(vocab))
        env = ImmutableSandboxedEnvironment(
            trim_blocks=True, lstrip_blocks=True, autoescape=False
        )
        env.filters["tojson"] = lambda val, **opts: json.dumps(
            val, ensure_ascii=False, **opts
        )
        self.template = env.from_string(
            template.read_text(encoding="utf8")
            .replace("{%- generation -%}", "")
            .replace("{%- endgeneration -%}", "")
        )
        self.tool = self.tk.token_to_id("<|content_invoke_tool_json|>")
        need(
            self.tool is not None and self.tk.get_vocab_size() == 200058, "special ids"
        )
        need(
            self.tk.encode(
                "<|message_user|><|content_text|><|end_message|><|content_model_end_sampling|>",
                add_special_tokens=False,
            ).ids
            == [200000, 200004, 200010, 200006],
            "bad tokens",
        )

    def encode(self, text):
        return self.tk.encode(text, add_special_tokens=False).ids

    def render(self, body):
        messages = copy.deepcopy(body["messages"])
        for m in messages:
            for c in m.get("tool_calls") or []:
                args = c["function"]["arguments"]
                c["function"]["arguments"] = (
                    json.loads(args) if type(args) == str else args
                )
        effort = body.get("chat_template_kwargs", {}).get("reasoning_effort", "low")
        need(effort in ("none", "low"), "effort")
        text = self.template.render(
            messages=messages,
            tools=body.get("tools"),
            reasoning_effort=effort,
            raise_exception=fail,
            add_generation_prompt=True,
        )
        return self.encode(text)

    def decode(self, ids):
        return self.tk.decode(ids, skip_special_tokens=False)

    def answer(self, ids, finish, ntok):
        # Never expose hidden fields or repair malformed JSON. The native format has no call IDs.
        ids = list(ids)
        texts = []
        tools = []
        reason_count = 0
        segments = []
        if ids and ids[-1] == 200006:
            ids.pop()
        while ids:
            need(ids.pop(0) == 200001, "missing role token")
            name = []
            while ids and ids[0] < 200000:
                name.append(ids.pop(0))
            if not ids and finish == "length":
                break
            need(ids, "truncated role")
            kind = ids.pop(0)
            if finish == "length" and 200010 not in ids:
                # Only expose an incomplete visible-text segment. A partial tool
                # request is never executable and hidden fields are never text.
                if kind == 200004 and not name and all(x < 200000 for x in ids):
                    texts.append(self.decode(ids))
                break
            end = ids.index(200010)
            part, ids = ids[:end], ids[end + 1 :]
            need(all(x < 200000 for x in part), "unexpected delimiter")
            segments.append([kind, len(part)])
            if kind == 200008:
                reason_count += len(part)
            elif kind == 200004 and not name:
                texts.append(self.decode(part))
            elif kind == self.tool:

                def strict(pairs):
                    need(len(dict(pairs)) == len(pairs), "duplicate key")
                    return dict(pairs)

                item = json.loads(
                    self.decode(part), object_pairs_hook=strict, parse_constant=fail
                )
                need(
                    set(item) == {"name", "args"}
                    and item["name"] == self.decode(name)
                    and type(item["args"]) == dict,
                    "invalid invocation",
                )
                tools.append(
                    dict(
                        id="native_" + str(ntok) + "_" + str(len(tools)),
                        type="function",
                        function=dict(
                            name=item["name"], arguments=json.dumps(item["args"])
                        ),
                    )
                )
            else:
                raise ValueError("invalid role")
        message = dict(role="assistant", content="".join(texts) or None)
        if tools and finish != "length":
            message["tool_calls"] = tools
        return dict(
            choices=[
                dict(
                    message=message,
                    finish_reason=(
                        "length"
                        if finish == "length"
                        else "tool_calls"
                        if tools
                        else "stop"
                    ),
                )
            ],
            native_reason_count=reason_count,
            segments=segments,
        )
