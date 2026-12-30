"""Public model observations, retained evidence, and independent source health.

Only public metadata is fetched. No inference calls or remote code execution.
"""

import ast
import base64
import gzip
import hashlib
from http.client import HTTPException
import json
import io
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
import re
import tarfile
import time
import urllib.error
import urllib.request
import uuid
from urllib.parse import quote, urljoin, urlsplit


SOURCES = (
    {"id": "aitracker-feed", "name": "AI Tracker 消息", "kind": "feed", "interval": 300,
     "url": "https://live.aitracker.bot/feeds/all.json"},
    {"id": "aitracker-catalog", "name": "AI Tracker 目录", "kind": "tracker", "interval": 900,
     "url": "https://live.aitracker.bot/api/model-pages"},
    {"id": "openrouter", "name": "OpenRouter · 文本输出", "kind": "openrouter", "interval": 300,
     "url": "https://openrouter.ai/api/v1/models"},
    {"id": "models-dev", "name": "models.dev · OpenCode", "kind": "models-dev", "interval": 900,
     "url": "https://models.dev/api.json"},
    {"id": "huggingface-deepseek", "name": "Hugging Face · DeepSeek", "kind": "huggingface", "interval": 900,
     "url": "https://huggingface.co/api/models?author=deepseek-ai&sort=lastModified&direction=-1&limit=100&full=true"},
    {"id": "openai-sdk", "name": "OpenAI SDK", "kind": "sdk", "model_alias": "ChatModel", "interval": 900,
     "url": "https://api.github.com/repos/openai/openai-python/contents/src/openai/types/shared/chat_model.py?ref=main"},
    {"id": "anthropic-sdk", "name": "Anthropic SDK", "kind": "sdk", "model_alias": "Model", "interval": 900,
     "url": "https://api.github.com/repos/anthropics/anthropic-sdk-python/contents/src/anthropic/types/model.py?ref=main"},
    {"id": "huggingface-qwen", "name": "Hugging Face · Qwen", "kind": "huggingface", "interval": 900,
     "url": "https://huggingface.co/api/models?author=Qwen&sort=lastModified&direction=-1&limit=100&full=true"},
    {"id": "huggingface-minimax", "name": "Hugging Face · MiniMax", "kind": "huggingface", "interval": 900,
     "url": "https://huggingface.co/api/models?author=MiniMaxAI&sort=lastModified&direction=-1&limit=100&full=true"},
    {"id": "huggingface-moonshot", "name": "Hugging Face · Moonshot", "kind": "huggingface", "interval": 900,
     "url": "https://huggingface.co/api/models?author=moonshotai&sort=lastModified&direction=-1&limit=100&full=true"},
    {"id": "huggingface-mistral", "name": "Hugging Face · Mistral", "kind": "huggingface", "interval": 900,
     "url": "https://huggingface.co/api/models?author=mistralai&sort=lastModified&direction=-1&limit=100&full=true"},
    {"id": "gemini-cli-build", "name": "Gemini CLI · 公开构建", "kind": "gemini-build", "interval": 3600,
     "url": "https://registry.npmjs.org/@google/gemini-cli-core/latest"},
)
HEADER_NAMES = {"content-type", "date", "age", "etag", "last-modified", "cache-control", "link", "retry-after"}
GEMINI_PACKAGE = "@google/gemini-cli-core"
GEMINI_MODELS_PATH = "package/dist/src/config/models.js"


def timestamp(value):
    return value.astimezone(timezone.utc).isoformat()


def parse_time(value):
    if not isinstance(value, str):
        raise ValueError("Timestamp must be a string")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Timestamp has no timezone")
    return result


def empty_state():
    return {"checked_at": None, "sources": {}, "events": []}


def load_state(directory):
    path = Path(directory) / "state.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else empty_state()


def _fetch(url, headers, deadline):
    started = time.monotonic()
    download_deadline = started + 90
    deadline = min(deadline, download_deadline)
    timeout_message = ("Source download exceeded 90 seconds" if deadline == download_deadline
                       else "Monitor collection exceeded 240 seconds")
    remaining = deadline - started
    if remaining <= 0:
        raise TimeoutError("Monitor collection exceeded 240 seconds")
    request = urllib.request.Request(url, headers={
        "Accept": "application/json", "User-Agent": "stealthprint-monitor/0.1", **headers,
    })
    try:
        response = urllib.request.urlopen(request, timeout=min(25, remaining))
    except urllib.error.HTTPError as error:
        if error.code != 304:
            raise
        response = error
    with response:
        if time.monotonic() >= deadline:
            raise TimeoutError(timeout_message)
        headers = {}
        for name, value in response.headers.items():
            name = name.lower()
            if name in HEADER_NAMES:
                # Link is a list field; separate lines are equivalent to one comma-separated value.
                if name == "link" and name in headers:
                    value = headers[name] + ", " + value
                headers[name] = value
        if response.code == 304:
            return 304, headers, b""
        chunks, size = [], 0
        while True:
            if time.monotonic() >= deadline:
                raise TimeoutError(timeout_message)
            chunk = response.read1(64 * 1024)
            if time.monotonic() >= deadline:
                raise TimeoutError(timeout_message)
            if not chunk:
                break
            size += len(chunk)
            if size > 20 * 1024 * 1024:
                raise ValueError("Source response exceeds 20 MiB")
            chunks.append(chunk)
        body = b"".join(chunks)
        length = response.headers.get("Content-Length")
        if length is not None and size != int(length):
            raise ValueError("Source response is truncated")
        return response.code, headers, body


def _http_url(value):
    if not isinstance(value, str):
        raise ValueError("Source URL must be a string")
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("Source item must link to an HTTP(S) URL")
    return value


def _index(rows):
    result = {}
    for identity, record in rows:
        if not isinstance(identity, str) or not identity or identity in result:
            raise ValueError("Source has an empty or duplicate identifier")
        if not isinstance(record["name"], str) or not record["name"]:
            raise ValueError("Source item has no name")
        _http_url(record["url"])
        result[identity] = record
    return result


def _array_field(payload, key):
    rows = payload[key]
    if not isinstance(rows, list):
        raise ValueError(f"Source field {key!r} must be a JSON array")
    return rows


def _huggingface_files(item):
    files = []
    for sibling in _array_field(item, "siblings"):
        name = sibling.get("rfilename") if isinstance(sibling, dict) else None
        if not isinstance(name, str) or not name:
            raise ValueError("Hugging Face file entry must have a nonempty rfilename")
        files.append(name)
    return sorted(files)


def _normalize(source, payload):
    kind = source["kind"]
    if not isinstance(payload, list if kind == "huggingface" else dict):
        raise ValueError("Source response has an invalid top-level shape")
    if kind == "feed":
        rows = []
        for item in _array_field(payload, "items"):
            parse_time(item["date_published"])
            if not isinstance(item["content_text"], str):
                raise ValueError("Feed item has invalid text")
            tags = item.get("tags", [])
            if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
                raise ValueError("Feed tags must be an array of strings")
            rows.append((item["id"], {"name": item["title"], "url": item["url"],
                         "published_at": item["date_published"], "summary": item["content_text"],
                         "tags": tags}))
        return _index(rows)
    if kind == "tracker":
        return _index((item["slug"], {"name": item["model"], "maker": item.get("maker"),
                      "url": "https://live.aitracker.bot" + item["path"], "stage": item["stage"]})
                      for item in _array_field(payload, "pages"))
    if kind == "openrouter":
        links = payload.get("links", {})
        if not isinstance(links, dict):
            raise ValueError("OpenRouter pagination metadata is invalid")
        if links.get("next"):
            raise ValueError("OpenRouter returned an incomplete paginated catalog")
        items = _array_field(payload, "data")
        if payload.get("total_count", len(items)) != len(items):
            raise ValueError("OpenRouter catalog count does not match total_count")
        fields = ("canonical_slug", "alias_target", "context_length", "architecture", "pricing",
                  "supported_parameters", "expiration_date")
        return _index((item["id"], {"name": item["name"],
                      "url": "https://openrouter.ai/" + quote(item["id"], safe="/:"),
                      **{key: sorted(item[key]) if key == "supported_parameters" and isinstance(item.get(key), list)
                         else item.get(key) for key in fields}}) for item in items)
    if kind == "models-dev":
        models = payload["opencode"]["models"]
        if not isinstance(models, dict):
            raise ValueError("OpenCode catalog must be an object")
        fields = ("status", "limit", "modalities", "cost", "reasoning", "canonical_model_id")
        return _index((key, {"name": item["name"], "url": "https://models.dev/#opencode",
                      **{field: item.get(field) for field in fields}}) for key, item in models.items())
    if kind == "huggingface":
        return _index((item["id"], {"name": item["id"],
                      "url": "https://huggingface.co/" + quote(item["id"], safe="/"),
                      "revision": item["sha"], "pipeline_tag": item.get("pipeline_tag"),
                      "gated": item.get("gated"), "files": _huggingface_files(item)})
                      for item in payload)
    if kind == "sdk":
        if payload["encoding"] != "base64":
            raise ValueError("Unsupported SDK file encoding")
        tree = ast.parse(base64.b64decode(payload["content"]).decode("utf-8"))
        models = set()
        alias = source["model_alias"]
        # Other aliases, function annotations and class fields can use Literal too.
        for statement in tree.body:
            if isinstance(statement, ast.Assign):
                targets = statement.targets
            elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
                targets = [statement.target]
            else:
                continue
            if not any(isinstance(target, ast.Name) and target.id == alias for target in targets):
                continue
            for node in ast.walk(statement.value):
                if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == "Literal":
                    values = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
                    models.update(value.value for value in values
                                  if isinstance(value, ast.Constant) and isinstance(value.value, str))
        if not models:
            raise ValueError(f"SDK file contains no model literals for {alias}")
        notes = [node.value.value for node in tree.body if isinstance(node, ast.Expr)
                 and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)]
        return _index([("model-types", {"name": payload["name"], "url": payload["html_url"],
                        "models": sorted(models), "notes": notes})])
    raise ValueError("Unknown source kind: " + kind)


_LINK_TARGET = re.compile(r'[ \t,]*<([^<>]*)>')
_LINK_PARAM = re.compile(
    r'\s*;\s*([^=,;\s]+)(?:\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^",;\s]+)))?'
)


def _next_link(header):
    """Find a next relation without treating quoted titles or URI commas as separators."""
    pos, target = 0, None
    while pos < len(header):
        match = _LINK_TARGET.match(header, pos)
        if not match:
            if not header[pos:].strip(' \t,'):
                break
            raise ValueError("Malformed catalog Link header")
        href, params = match[1], {}
        pos = match.end()
        while (param := _LINK_PARAM.match(header, pos)):
            value = re.sub(r'\\(.)', r'\1', param[2]) if param[2] is not None else param[3]
            params.setdefault(param[1].lower(), value or "")
            pos = param.end()
        while pos < len(header) and header[pos] in ' \t':
            pos += 1
        if pos < len(header) and header[pos] != ',':
            raise ValueError("Malformed catalog Link separator")
        if "next" in params.get("rel", "").lower().split():
            if "anchor" in params or not href or target not in (None, href):
                raise ValueError("Ambiguous catalog pagination link")
            target = href
    return target


def _unique_object(pairs):
    """Reject ambiguous JSON before a later field can hide catalog evidence."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Source JSON contains a duplicate object member")
        result[key] = value
    return result


def _collect(source, previous, deadline):
    request_headers = {}
    if source["kind"] != "huggingface":
        if previous.get("etag"):
            request_headers["If-None-Match"] = previous["etag"]
        elif previous.get("last_modified"):
            request_headers["If-Modified-Since"] = previous["last_modified"]
    url, seen, responses, records = source["url"], set(), [], []
    while url:
        if url in seen or len(seen) >= 50:
            raise ValueError("Pagination did not finish within 50 unique pages")
        seen.add(url)
        code, headers, body = _fetch(url, request_headers if not responses else {}, deadline)
        if code == 304:
            if responses or "inventory" not in previous:
                raise ValueError("Received 304 without a complete stored baseline")
            if not request_headers:
                raise ValueError("Received 304 for an unconditional catalog request")
            return None, headers, None
        if code != 200:
            raise ValueError("Unexpected source HTTP status: " + str(code))
        text = body.decode("utf-8")
        data = json.loads(text, object_pairs_hook=_unique_object)
        responses.append({"url": url, "status": code, "headers": headers, "body": text})
        if source["kind"] == "gemini-build":
            inventory, envelope = _collect_gemini_build(data, previous, responses, deadline)
            return inventory, headers, envelope
        if source["kind"] != "huggingface":
            return _normalize(source, data), headers, {"responses": responses}
        if not isinstance(data, list):
            raise ValueError("Hugging Face page must be a JSON array")
        records.extend(data)
        link = _next_link(headers.get("link", ""))
        # A Link target is a URI reference relative to the page that supplied it.
        url = urljoin(url, link) if link is not None else None
        if url and (urlsplit(url).scheme, urlsplit(url).netloc, urlsplit(url).path) != (
                urlsplit(source["url"]).scheme, urlsplit(source["url"]).netloc, urlsplit(source["url"]).path):
            raise ValueError("Pagination left the source endpoint")
    return _normalize(source, records), responses[0]["headers"], {"responses": responses}


def _gemini_identifiers(text):
    # This published file exports model constants. Ignore comments, aliases and
    # runtime assignments; never execute the JavaScript or scan arbitrary files.
    text = re.sub(r"/\*.*?\*/|//[^\n]*", "", text, flags=re.DOTALL)
    declarations = re.findall(r"(?:^|(?<=;))\s*export\s+(?:const|let)\s+([A-Z][A-Z0-9_]*MODEL)\s*=\s*([^;]+);", text, re.MULTILINE)
    models = {}
    for symbol, value in declarations:
        literal = re.fullmatch(r"(['\"])((?:gemini|gemma)-[A-Za-z0-9._-]+)\1", value.strip())
        if literal:
            models.setdefault(literal[2], []).append(symbol)
        elif not re.fullmatch(r"(['\"])[^'\"\\\n]*\1|[A-Z][A-Z0-9_]*", value.strip()):
            raise ValueError("Gemini model declaration is no longer a simple literal or static alias")
    if not models:
        raise ValueError("Gemini build contains no exported model identifiers")
    return _index((identity, {"name": identity,
                   "url": "https://www.npmjs.com/package/" + GEMINI_PACKAGE,
                   "file": GEMINI_MODELS_PATH, "symbols": sorted(set(symbols))})
                  for identity, symbols in sorted(models.items()))


def _collect_gemini_build(payload, previous, responses, deadline):
    if not isinstance(payload, dict) or payload.get("name") != GEMINI_PACKAGE:
        raise ValueError("Unexpected Gemini npm package")
    version = payload["version"]
    if not isinstance(version, str) or not version:
        raise ValueError("Gemini package version is missing")
    dist = payload["dist"]
    url = _http_url(dist["tarball"])
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.netloc != "registry.npmjs.org"
            or not parts.path.startswith("/" + GEMINI_PACKAGE + "/-/gemini-cli-core-")
            or not parts.path.endswith(".tgz") or parts.query or parts.fragment):
        raise ValueError("Gemini archive left the expected npm package")
    integrity = dist["integrity"]
    if not isinstance(integrity, str) or not integrity.startswith("sha512-"):
        raise ValueError("Gemini archive requires SHA-512 integrity")
    digest = base64.b64decode(integrity[len("sha512-"):], validate=True)
    if len(digest) != 64:
        raise ValueError("Gemini archive has an invalid SHA-512 digest")
    package = {"name": GEMINI_PACKAGE, "version": version, "integrity": integrity, "tarball": url}
    envelope = {"responses": responses, "package": package}
    if previous.get("artifact", {}).get("integrity") == integrity and "inventory" in previous:
        return previous["inventory"], envelope
    code, headers, archive = _fetch(url, {"Accept": "application/octet-stream"}, deadline)
    if code != 200 or hashlib.sha512(archive).digest() != digest:
        raise ValueError("Gemini archive failed its status or integrity check")
    selected, expanded, entries = None, 0, 0
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r|gz") as bundle:
        for member in bundle:
            expanded += member.size
            entries += 1
            if expanded > 128 * 1024 * 1024 or entries > 10000:
                raise ValueError("Gemini archive exceeds the inspection limit")
            if member.name == GEMINI_MODELS_PATH:
                if selected is not None or not member.isfile() or member.size > 2 * 1024 * 1024:
                    raise ValueError("Gemini model file is duplicated, non-regular or too large")
                with bundle.extractfile(member) as stream:
                    selected = stream.read()
                if len(selected) != member.size:
                    raise ValueError("Gemini model file is truncated")
    if selected is None:
        raise ValueError("Gemini archive is missing the expected model file")
    text = selected.decode("utf-8")
    inventory = _gemini_identifiers(text)
    envelope["artifact"] = {"url": url, "status": code, "headers": headers,
                            "integrity_verified": True, "bytes": len(archive),
                            "files": [{"path": GEMINI_MODELS_PATH,
                                       "sha256": hashlib.sha256(selected).hexdigest(), "body": text}]}
    return inventory, envelope


def _save_evidence(directory, envelope):
    body = json.dumps(envelope, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
    digest = hashlib.sha256(body).hexdigest()
    relative = "evidence/" + digest + ".json.gz"
    path = directory / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    compressed = gzip.compress(body, mtime=0)
    try:
        if path.read_bytes() == compressed:
            return relative
    except FileNotFoundError:
        pass
    # Publish only complete bytes, including when repairing an older partial file.
    # A unique sibling created like the final file keeps umask-based permissions.
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_bytes(compressed)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return relative


def _events(source, before, after, observed_at, old_evidence, evidence, previous_events):
    latest = {item["entity_id"]: item for item in previous_events if item["source_id"] == source["id"]}
    events = []
    for identity in sorted(before.keys() | after.keys()):
        old, new = before.get(identity), after.get(identity)
        if old == new:
            continue
        if old is None:
            kind = "reported" if source["kind"] == "feed" else "restored" if latest.get(identity, {}).get("kind") == "missing" else "added"
        else:
            kind = "missing" if new is None else "changed"
        event = {"source_id": source["id"], "entity_id": identity, "kind": kind,
                 "observed_at": observed_at, "published_at": (new or old).get("published_at"),
                 "before": old, "after": new,
                 "before_evidence": latest.get(identity, {}).get("evidence", old_evidence) if source["kind"] == "feed" else old_evidence,
                 "evidence": evidence}
        event["id"] = hashlib.sha256(json.dumps(event, sort_keys=True).encode()).hexdigest()[:24]
        events.append(event)
    return events


def candidate_ids(event, source_kind, previous_events):
    """Identifiers first seen in retained source history, never an identity verdict."""
    if source_kind in ("feed", "tracker") or event["kind"] in ("missing", "restored", "reported"):
        return []
    if source_kind == "sdk":
        before = set((event.get("before") or {}).get("models", []))
        for previous in previous_events:
            if previous["id"] == event["id"]:
                break
            if previous["source_id"] == event["source_id"]:
                for record in (previous.get("before"), previous.get("after")):
                    before.update((record or {}).get("models", []))
        after = (event.get("after") or {}).get("models", [])
        return sorted(set(after) - set(before))
    return [event["entity_id"]] if event["kind"] == "added" else []


def refresh_monitor(directory, sources=SOURCES, now=None):
    """Commit one local snapshot; one broken source cannot erase another's data."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    now = now or datetime.now(timezone.utc)
    observed_at = timestamp(now)
    state = load_state(directory)
    deadline = time.monotonic() + 240
    for source in sources:
        previous = state["sources"].get(source["id"], {})
        if previous.get("next_check_at") and parse_time(previous["next_check_at"]) > now:
            continue
        status = {**previous, "name": source["name"], "url": source["url"], "kind": source["kind"],
                  "interval": source["interval"], "checked_at": observed_at,
                  "next_check_at": timestamp(now + timedelta(seconds=source["interval"]))}
        try:
            inventory, headers, envelope = _collect(source, previous, deadline)
            if time.monotonic() >= deadline:
                raise TimeoutError("Monitor collection exceeded 240 seconds")
            if inventory is not None:
                before = previous.get("inventory", {})
                if source["kind"] == "feed":
                    inventory = {**before, **inventory}
                if inventory != before or "inventory" not in previous:
                    evidence = _save_evidence(directory, envelope)
                    if "inventory" in previous or source["kind"] == "feed":
                        state["events"].extend(_events(source, before, inventory, observed_at,
                                                      previous.get("evidence"), evidence, state["events"]))
                    status.update(inventory=inventory, evidence=evidence, last_changed_at=observed_at)
                status["baseline_at"] = previous.get("baseline_at", observed_at)
                status["etag"] = headers.get("etag")
                status["last_modified"] = headers.get("last-modified")
                if source["kind"] == "gemini-build":
                    status["artifact"] = envelope["package"]
            status.update(last_success_at=observed_at, error=None)
        except (OSError, HTTPException, ValueError, KeyError, TypeError, SyntaxError, tarfile.TarError, EOFError) as error:
            status["error"] = type(error).__name__ + ": " + str(error)
            if isinstance(error, urllib.error.HTTPError):
                retry = error.headers.get("Retry-After")
                if retry:
                    try:
                        retry_at = now + timedelta(seconds=int(retry)) if retry.isdigit() else parsedate_to_datetime(retry)
                        status["next_check_at"] = timestamp(max(parse_time(status["next_check_at"]), retry_at))
                    except (ValueError, TypeError, OverflowError):
                        pass  # Malformed upstream Retry-After does not replace the ordinary interval.
                error.close()
        state["sources"][source["id"]] = status
    state["checked_at"] = observed_at
    while True:
        temporary = directory / ("state.json." + uuid.uuid4().hex + ".tmp")
        try:
            stream = temporary.open("x", encoding="utf-8")
        except FileExistsError:
            continue
        break
    try:
        with stream:
            stream.write(json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
        temporary.replace(directory / "state.json")
    finally:
        temporary.unlink(missing_ok=True)
    return state


def group_updates(snapshot):
    """Read the existing dated Tracker history without inventing observation dates."""
    pages = {"https://live.aitracker.bot" + page["path"]: page for page in snapshot["catalog"]["pages"]}
    groups = {}
    for item in snapshot["feed"]["items"]:
        url = _http_url(item["url"])
        page = pages.get(url)
        if url not in groups:
            groups[url] = {"url": url, "model": page["model"] if page else item["title"],
                           "maker": (page.get("maker") or "来源未注明") if page else "来源未注明", "events": []}
        groups[url]["events"].append(item)
    for group in groups.values():
        group["events"].sort(key=lambda item: item["date_published"], reverse=True)
    return sorted(groups.values(), key=lambda group: group["events"][0]["date_published"], reverse=True)
