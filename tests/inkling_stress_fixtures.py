"""Deterministic, local-only civilian chat fixtures; never execute model output.

Only messages, max_tokens and extra are request fields. Expected answers stay
local. Tool histories simulate prior turns; no tool implementation is needed.
"""

import base64
import io
import json


def _user(content):
    return {"role": "user", "content": content}


def _case(key, category, content, expected, scorer="json"):
    return {
        "id": f"{category}-{key}", "category": category, "messages": [_user(content)],
        "max_tokens": 512, "expected": expected, "scorer": scorer, "extra": {},
    }


def _logic():
    # The correction overwrites (rather than increments) one early target row.
    rows = [f"POST R{i:03} dept={('jade','rose','amber')[i % 3]} units={i % 11 + 2}"
            for i in range(108)]
    return [
        _case("midnight", "logic", "A tram departs 23:47 on day 1. Ride 38 minutes, wait "
              "17 minutes, then ride 44 minutes. Reply only with local 24-hour HH:MM.", "01:26", "text"),
        _case("allocation", "logic", "Allocate 31 seats among Elm, Bay, Fir, proportional to "
              "votes 49,32,19. Take floors of exact quotas, then award remaining seats by largest "
              "fractional remainders. Output only a JSON array in Elm,Bay,Fir order.", [15, 10, 6]),
        _case("queue", "logic", "Five distinct shops J K L M N open in five successive slots. "
              "K is exactly two slots after J. N opens first. L immediately follows K. J precedes M. "
              "Output only the JSON array of shop letters from first to last.", ["N", "J", "M", "K", "L"]),
        _case("ledger", "logic", "The following ledger has one POST per record. Later SET and VOID "
              "lines replace units and remove a record respectively. Sum the remaining units of jade "
              "records only. Reply only with a decimal integer.\n" + "\n".join(rows) +
              "\nSET R003 units=18\nVOID R078\nSET R017 units=89", str(sum(i % 11 + 2 for i in range(0, 108, 3)
                                                                        if i not in (3, 78)) + 18), "text"),
        _case("dial", "logic", "A dial has positions 0 through 10 in increasing clockwise order, "
              "wrapping around. Start at 3. Repeat these three moves 8 times: clockwise 7, "
              "counterclockwise 2, clockwise 4. Which position? Reply only with the integer.", "9", "text"),
    ]


def _structure():
    return [
        _case("rank", "structure", "Rows (name,score,eligible): Li 18 yes; Ma 21 no; Ox 18 yes; "
              "Ed 14 yes; Ar 18 yes. Filter to eligible, sort by score descending then name "
              "ascending. Return only JSON with keys names (first three names) and omitted "
              "(number of eligible names not shown).", {"names": ["Ar", "Li", "Ox"], "omitted": 1}),
        _case("csv", "structure", 'Emit just three CSV lines, header name,stock then rows in input '
              'order. Double-quote a field only if required; double an embedded quote. Rows: '
              'name = Clay, blue with stock 3; name = 7" frame with stock 9.',
              'name,stock\n"Clay, blue",3\n"7"" frame",9', "text"),
        _case("pivot", "structure", "Visits are (room,shift): A day, C night, C night, A night. "
              "Return only a JSON object mapping EACH of A,B,C to its [day,night] counts. "
              "Include rooms and shifts with zero visits.", {"A": [1, 1], "B": [0, 0], "C": [0, 2]}),
        _case("nullable", "structure", "Return only a JSON array of [name,quantity] rows in input "
              "order. A dash means unknown (JSON null); zero stays a number. Drop cancelled rows. "
              "Input: elm|-|active; bay|0|active; ash|2|cancelled; oak|7|active.",
              [["elm", None], ["bay", 0], ["oak", 7]]),
        _case("compact", "structure", "Convert 'map map pen map ink ink ink' to run-length notation. "
              "Keep separated runs separate. Write each lowercase token, colon, count; join runs "
              "with | and no spaces. Reply with that single line only.", "map:2|pen:1|map:1|ink:3", "text"),
    ]


def _code():
    return [
        _case("alias", "code", "Trace Python without running it. Output only JSON [a,b,c].\n"
              "a=[1,4]; b=a; c=a[:]; b.append(c.pop(0)); c += [9]", [[1, 4, 1], [1, 4, 1], [4, 9]]),
        _case("slice", "code", "A function should return the final k items of xs for any integer "
              "k >= 0. Today it uses `return xs[-k:]`. Which replacement passes for ALL such k? "
              "A: return xs[k:]  B: return xs[-k:] if k else xs[:0]  C: return xs[len(xs)-k:]  "
              "Choose only the uppercase letter.", "B", "text"),
        _case("stable", "code", "Trace Python stable sorts. Reply only with the JSON array of names.\n"
              "rows=[('elm',2),('ash',1),('bay',2),('fir',1)]\n"
              "rows.sort(key=lambda r:r[0], reverse=True)\nrows.sort(key=lambda r:r[1])\n"
              "names=[r[0] for r in rows]", ["fir", "ash", "elm", "bay"]),
        _case("merge", "code", "Merge independent edits: base Python expression `round(price * count, 1)`; "
              "left branch changes quantity to `max(0, count)`; right branch changes precision to 2. "
              "After merging, give only a JSON array of numeric results for (price,count) = "
              "(1.125,3), (10.75,-1), (2.125,1). Use Python round (ties to even).", [3.38, 0, 2.12]),
        _case("invariant", "code", "Python function longest(xs) should count the longest consecutive "
              "run of equal items. It starts best=cur=0 and prev=None. For each x it sets "
              "cur=cur+1 if x==prev else 1; best=max(best,cur); but forgets prev=x. It returns best. "
              "Which tests FAIL without that assignment? A: []; B: [7]; C: [2,2,1]; D: [3,4,3]; "
              "E: ['x','x','x']. Reply only with a JSON array of failing letters in given order.", ["C", "E"]),
    ]


def _tool(name, description, **properties):
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": {k: {"type": v} for k, v in properties.items()},
                           "required": list(properties), "additionalProperties": False}}}


def _turn(name, args, result):
    call_id = "call_fixture_1"
    return [{"role": "assistant", "content": None, "tool_calls": [{"id": call_id, "type": "function",
             "function": {"name": name, "arguments": json.dumps(args)}}]},
            {"role": "tool", "tool_call_id": call_id, "content": json.dumps(result)}]


def _tools():
    lookup = _tool("lookup_bin", "Read one bin from the synthetic inventory.", aisle="string", bin="integer")
    count = _tool("count_aisle", "Count all stock on one aisle.", aisle="string")
    page = _tool("list_page", "Read synthetic catalog page; blank cursor selects the first page.", cursor="string")
    cases = []

    def add(key, prompt, specs, expected, history=(), scorer="tool"):
        c = _case(key, "tools", prompt, expected, scorer)
        c["extra"] = {"tools": specs, "tool_choice": "auto"}
        c["messages"].extend(history)
        cases.append(c)

    add("select", "Fetch just bin 4 in aisle teal. Call the appropriate function exactly once; "
        "do not guess or narrate.", [count, lookup], {"name": "lookup_bin", "arguments": {"aisle": "teal", "bin": 4}})
    add("cursor", "Find catalog item LIME. Call list_page one page at a time; when absent, use "
        "the returned next cursor verbatim to continue. Only issue the next call.", [page],
        {"name": "list_page", "arguments": {"cursor": "B7-Q4"}},
        _turn("list_page", {"cursor": ""}, {"items": ["MOSS", "FLAX"], "next": "B7-Q4"}))
    add("correct", "Read bin 6 of aisle lime.", [lookup, count],
        {"name": "lookup_bin", "arguments": {"aisle": "lime", "bin": 9}},
        _turn("lookup_bin", {"aisle": "lime", "bin": 6}, {"units": 40}) +
        [_user("Correction: I meant bin 9 of the same aisle. Make exactly one fresh lookup, no prose.")])
    add("stop", "Look up aisle umber bin 2. When the result arrives, return only JSON "
        "{\"usable\": <units minus reserved>} without calling again.", [lookup], {"usable": 12},
        _turn("lookup_bin", {"aisle": "umber", "bin": 2}, {"units": 17, "reserved": 5}), "json")
    add("missing", "Read one bin in aisle lake. Do not call until you have a bin number; if "
        "it is missing, reply with only JSON listing missing argument names under key missing.",
        [lookup], {"missing": ["bin"]}, scorer="json")
    return cases


def _vision():
    # Pillow is needed only for building these cases. Drawing on small canvases
    # then integer-upscaling keeps labels legible without system font files.
    from PIL import Image, ImageDraw

    def picture(key, question, expected, draw_scene, scorer="json"):
        im = Image.new("RGB", (220, 136), "white")
        draw_scene(ImageDraw.Draw(im))
        data = io.BytesIO()
        im.resize((660, 408), Image.Resampling.NEAREST).save(data, format="PNG")
        url = "data:image/png;base64," + base64.b64encode(data.getvalue()).decode("ascii")
        return _case(key, "vision", [{"type": "text", "text": question},
                     {"type": "image_url", "image_url": {"url": url}}], expected, scorer)

    def bars(d):
        for n in range(0, 9, 2):
            y = 110 - n * 11
            d.line((27, y, 208, y), fill="#b5b5b5")
            d.text((10, y - 6), str(n), fill="black")
        for x, label, value in [(48, "P", 6), (97, "Q", 2), (146, "R", 8)]:
            d.rectangle((x, 110 - 11 * value, x + 23, 110), fill="#477bb0")
            d.text((x + 7, 114), label, fill="black")

    def label(d):
        d.rectangle((16, 15, 203, 121), outline="black", width=2)
        for y, line in [(25, "WAREHOUSE COPY"), (58, "LOT: FERN-274"), (82, "RACK: 39")]:
            d.text((40, y), line, fill="black")

    def shapes(d):
        for i, shape in enumerate("rssbrsbrssbr"):
            x, y = 15 + i % 4 * 50, 9 + i // 4 * 43
            if shape == "s":
                d.rectangle((x, y, x + 23, y + 23), fill="#d44138")
            else:
                d.ellipse((x, y, x + 23, y + 23), fill="#d44138" if shape == "r" else "#2364ab")

    def table(d):
        for i, row in enumerate([("ROOM", "MON", "TUE"), ("ALDER", "14", "9"),
                                 ("MAPLE", "6", "18"), ("BIRCH", "12", "10")]):
            y = 12 + i * 31
            d.line((9, y + 18, 210, y + 18), fill="#aaa")
            for x, cell in zip((14, 100, 163), row):
                d.text((x, y), cell, fill="black")

    return [picture("bars", "Read the bar chart. Output only JSON [value of R, value of P minus value of Q].", [8, 4], bars),
            picture("lot", "Transcribe only the lot identifier, preserving case and punctuation.", "FERN-274", label, "text"),
            picture("shapes", "Count only circles. Return JSON with keys red and blue and their circle counts.",
                    {"red": 4, "blue": 3}, shapes),
            picture("table", "Which room has the largest increase from MON to TUE? Return only JSON with "
                    "keys room (as printed) and gain (number).", {"room": "MAPLE", "gain": 12}, table)]


def build_cases():
    """Return 24 independent synthetic request/answer records (requires Pillow)."""
    return _logic() + _structure() + _code() + _tools() + _vision()


def _strict_json(raw):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate key")
        return obj

    def invalid(constant):
        raise ValueError(constant)

    return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)


def _same(left, right):
    # Python otherwise equates True with 1 (and False with 0).
    if type(left) in (float, int) and type(right) in (float, int):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(right, dict):
        return left.keys() == right.keys() and all(_same(left[k], right[k]) for k in right)
    if isinstance(right, list):
        return len(left) == len(right) and all(_same(a, b) for a, b in zip(left, right))
    return left == right


def score(case, text, tool_calls):
    """Score final content/calls only; reject malformed JSON, extra calls or prose."""
    expected, mode = case["expected"], case["scorer"]
    if text is None:
        text = ""
    if not isinstance(text, str):
        return False, "non-text content"
    text = text.strip().replace("\r\n", "\n")
    if mode == "tool":
        if text or not isinstance(tool_calls, list) or len(tool_calls) != 1:
            return False, "expected one tool call only"
        call = tool_calls[0]
        if not isinstance(call, dict) or call.get("type") != "function" or not isinstance(call.get("function"), dict):
            return False, "malformed call"
        fn = call["function"]
        if fn.get("name") != expected["name"] or not isinstance(fn.get("arguments"), str):
            return False, "wrong tool name or argument encoding"
        text, expected = fn["arguments"], expected["arguments"]
    elif tool_calls:
        return False, "unexpected tool call"
    if mode == "text":
        ok = text == expected
    elif mode in ("json", "tool"):
        try:
            ok = _same(_strict_json(text), expected)
        except (ValueError, RecursionError):
            return False, "invalid JSON"
    else:
        raise ValueError(f"unknown scorer: {mode}")
    return ok, "match" if ok else "answer mismatch"
