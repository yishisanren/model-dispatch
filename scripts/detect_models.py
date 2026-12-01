#!/usr/bin/env python3
"""检测本机能用哪些模型（Codex 或 DeepSeek Harness）。只用标准库，输出 JSON，不打印任何密钥。
  detect_models.py --harness codex [--profile P]                          列出候选（不调用模型）
  detect_models.py --harness codex [--profile P] --probe M [通道::M ...]   实际调用，验证可用和能否看图（耗少量额度）
  detect_models.py --harness dsh                                          只列候选名单；验证和派工用 dsh 内置工具
  detect_models.py --selftest
--harness 填当前会话所在的工具；不能按装了哪个命令来猜。
Codex：只向「本次生效配置」（config.toml，加上 --profile 指定的那一个）里的通道发请求。
"""
import json, os, pathlib, random, re, secrets, shutil, struct, subprocess, sys, tempfile, urllib.parse, urllib.request, zlib

HOME = pathlib.Path(os.environ.get("CODEX_HOME") or pathlib.Path.home() / ".codex")
try:
    import tomllib as toml_lib
except ImportError:
    try:
        import tomli as toml_lib
    except ImportError:
        toml_lib = None
COLORS = {"red": b"\xff\x00\x00", "green": b"\x00\xff\x00", "blue": b"\x00\x00\xff", "yellow": b"\xff\xff\x00"}
LOCAL = ("localhost", "127.0.0.1", "::1")


def mini_toml(text):
    """Python 3.11 以下且没装 tomli 时的退路。
    shortcut: 只认段名和单行字符串，内联表、多行写法会漏；输出里会标明，需要完整解析就用 Python 3.11+。"""
    root, table, block = {}, None, None
    table = root
    for line in text.splitlines():
        if block:
            if block in line:
                block = None
            continue
        s = line.strip()
        m = re.match(r"\[\s*([^\[\]]+?)\s*\]\s*(#.*)?$", s)
        if m:
            table = root
            for part in re.findall(r'"[^"]*"|\'[^\']*\'|[^.\s]+', m.group(1)):
                table = table.setdefault(part.strip("\"'"), {})
            continue
        if s.startswith("[["):
            table = {}
            continue
        m = re.match(r"""([\w-]+)\s*=\s*("([^"]*)"|'([^']*)')\s*(#.*)?$""", s)
        if m:
            table[m.group(1)] = m.group(3) if m.group(3) is not None else m.group(4)
            continue
        for q in ('"""', "'''"):
            if s.count(q) == 1:
                block = q
    return root


def read(path, problems):
    try:
        text = path.read_text(encoding="utf-8-sig")
        return toml_lib.loads(text) if toml_lib else mini_toml(text)
    except FileNotFoundError:
        return {}
    except Exception as e:  # 解析错误信息可能带原文，只报类型
        problems.append(f"{path.name} 读取失败（{type(e).__name__}）")
        return {}


def merge(a, b):
    out = dict(a)
    for k, v in b.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def profile_names(base):
    files = [f.name[: -len(".config.toml")] for f in HOME.glob("*.config.toml")]
    return sorted(set(files) | set(base.get("profiles", {})))


def effective(profile, problems):
    base = read(HOME / "config.toml", problems)
    if not profile:
        return base, base
    if profile not in profile_names(base):
        sys.exit(f"没有这个 profile：{profile}。现有：{profile_names(base)}")
    legacy = base.get("profiles", {}).get(profile, {})
    return base, merge(merge(base, legacy), read(HOME / f"{profile}.config.toml", problems))


def configured(conf, problems):
    """生效配置里在用的型号，加上 agents/ 里指定过的型号。"""
    refs = []
    sources = [("生效配置", conf)] + [(f"agents/{f.name}", read(f, problems)) for f in sorted(HOME.glob("agents/*.toml"))]
    for name, c in sources:
        if isinstance(c.get("model"), str):
            refs.append({"model": c["model"], "provider": c.get("model_provider") or conf.get("model_provider"), "from": name})
    return refs


def models_url(base, params):
    u = urllib.parse.urlsplit(base)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("base_url 不是完整的 http(s) 地址")
    query = "&".join(filter(None, [u.query, urllib.parse.urlencode(params or {})]))
    return urllib.parse.urlunsplit((u.scheme, u.netloc, u.path.rstrip("/") + "/models", query, "")), u


def auth_headers(p):
    headers = dict(p.get("http_headers") or {})
    for header, var in (p.get("env_http_headers") or {}).items():
        if os.environ.get(var):
            headers[header] = os.environ[var]
    key = os.environ.get(p.get("env_key") or "") or p.get("experimental_bearer_token")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):  # 不跟跳转，免得密钥发到别的地址
        return None


def provider_models(p):
    missing = [v for v in [p.get("env_key"), *(p.get("env_http_headers") or {}).values()] if v and not os.environ.get(v)]
    try:  # 通道写法五花八门，任何一条出错都只记在它自己名下
        if not p.get("base_url"):
            return {"error": "没有 base_url"}
        url, u = models_url(p["base_url"], p.get("query_params"))
        headers = auth_headers(p)
        local = u.hostname in LOCAL
        if u.scheme == "http" and not local and (headers or u.query):
            return {"error": "远程地址是明文 http，没有发请求；型号名请向通道提供方要，再用 --probe 验证"}
        handlers = [NoRedirect] + ([urllib.request.ProxyHandler({})] if local else [])
        with urllib.request.build_opener(*handlers).open(urllib.request.Request(url, headers=headers), timeout=20) as r:
            return {"models": sorted(m["id"] for m in json.load(r)["data"])}
    except Exception as e:
        note = f"；环境变量未设置：{', '.join(missing)}" if missing else ""
        return {"error": f"{type(e).__name__} {getattr(e, 'code', '')}".strip() + note + "（沙箱里要先放开联网）"}


def catalog(codex):  # 这条子命令不接受 --profile；profile 里接的通道看 providers 那一栏
    try:
        r = subprocess.run([codex, "debug", "models"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        return [{"model": m["slug"], "can_see_images": "image" in m.get("input_modalities", []),
                 "description": m.get("description", "")}
                for m in json.loads(r.stdout)["models"] if m.get("visibility") != "hide"]
    except Exception as e:
        return {"error": f"codex debug models 读不到（{type(e).__name__}），版本可能过旧"}


def two_color_png(path, left, right, n=512):  # 64 像素实测会把两半认成同一种颜色
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    row = b"\x00" + COLORS[left] * (n // 2) + COLORS[right] * (n // 2)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(row * n)) + chunk(b"IEND", b""))


def words(text):
    return re.findall(r"[a-z0-9]+", text.lower())


def classify(stderr):
    """只返回类别和状态码。原始报错可能回显请求头，不外传。返回 (类别, 是否可以确定型号不可用)。"""
    s = "\n".join(l for l in stderr.splitlines() if re.match(r"\s*(error|stream error)", l, re.I)).lower()
    status = re.search(r"\b(?:status|http)\D{0,12}([45]\d\d)\b", s)
    code = f"（{status.group(1)}）" if status else ""
    if re.search(r"unexpected argument|unrecognized|unknown (option|flag)", stderr, re.I):
        return "Codex 版本不支持某个参数，请升级", False
    if re.search(r"model.{0,80}(not supported|not found|does not exist|not available|invalid)|(unknown|unsupported|invalid) model", s):
        return "型号不存在或当前账号、通道不支持" + code, True
    if re.search(r"\b40[13]\b|unauthorized|api key|authentication", s):
        return "鉴权失败" + code, False
    if re.search(r"\b429\b|rate limit|quota|usage limit", s):
        return "限流或额度用完" + code, False
    if re.search(r"connect|network|dns|timed? ?out|error sending request|sandbox|not permitted", s):
        return "网络或沙箱拦截" + code, False
    return "其他错误，在终端里手工跑一次派工命令看原因" + code, False


def exec_command(codex, spec, profile, workdir, out, flags):
    provider, _, model = spec.rpartition("::")
    cmd = [codex, "exec", "--skip-git-repo-check", "-s", "read-only", "-C", workdir, "-o", out, "-m", model]
    cmd += ["--ephemeral"] if "--ephemeral" in flags else []
    cmd += ["-p", profile] if profile else []
    cmd += ["-c", f"model_provider={provider}"] if provider else []  # 不加引号，Windows 的 .cmd 也能原样传过去
    return cmd


def call(codex, spec, profile, flags, prompt, colors=None):
    with tempfile.TemporaryDirectory() as d:
        out = pathlib.Path(d) / "out.txt"
        cmd = exec_command(codex, spec, profile, d, str(out), flags)
        if colors:
            two_color_png(pathlib.Path(d) / "c.png", *colors)
            cmd += ["-i", str(pathlib.Path(d) / "c.png")]
        try:
            r = subprocess.run(cmd + ["-"], input=prompt, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=180)
        except subprocess.TimeoutExpired:
            return None, ("180 秒超时", False)
        if r.returncode == 0 and out.exists():
            return out.read_text(encoding="utf-8", errors="replace"), None
        return None, classify(r.stderr)


def probe(codex, spec, profile, flags):
    left, right = random.sample(sorted(COLORS), 2)
    answer, _ = call(codex, spec, profile, flags,
                     "The attached image is split into a left half and a right half, each a solid color. Name the left "
                     "color, then the right color, choosing only from: red, green, blue, yellow. Reply with exactly two "
                     "words. Do not use tools or read files. If you cannot see an image, reply NONE.",
                     (left, right))
    if answer is not None and words(answer) == [left, right]:
        return {"spec": spec, "usable": True, "can_see_images": True}
    token = "ok" + secrets.token_hex(3)
    answer, error = call(codex, spec, profile, flags, f"Reply with exactly this and nothing else: {token}")
    if answer is not None and words(answer) == [token]:
        return {"spec": spec, "usable": True, "can_see_images": False}
    reason, unusable = error or ("调用成功但没按要求回复", False)
    return {"spec": spec, "usable": False if unusable else None, "reason": reason}


# ---------- DeepSeek Harness ----------
DSH_HOME = pathlib.Path(os.environ.get("DSH_HOME") or pathlib.Path.home() / ".dsh")


def dsh_entry(text, entry_id):
    """取出 patch 文件里某个顶层条目的原文。"""
    m = re.search(rf"^- id: {re.escape(entry_id)}[ \t]*\n(?:(?!- ).*(?:\n|$))*", text, re.M)
    return m.group(0).rstrip() + "\n" if m else None


def dsh_models(block):
    """从 llm-pi-ai 条目里读 通道 → 型号 → 输入类型。只认 dsh 自己写出来的缩进格式。
    shortcut: 按缩进逐行读，不做完整 YAML 解析；手写成行内数组以外的怪格式会漏，漏了就手工 --probe。"""
    out, stack, current = {}, [], None
    for line in block.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent, s = len(line) - len(line.lstrip()), re.sub(r"\s+#[^\"']*$", "", line.strip())
        while stack and stack[-1][0] >= indent:
            stack.pop()
        path = [k for _, k in stack]
        m = re.match(r"- id:\s*(.+)$", s)
        if m and path[-1:] == ["models"] and "providers" in path:
            provider = path[path.index("providers") + 1]
            current = {"model": m.group(1).strip("\"' "), "input": []}
            out.setdefault(provider, []).append(current)
            stack.append((indent, "-item"))
            continue
        if s.startswith("- ") and path[-1:] == ["input"] and current:
            current["input"].append(s[2:].strip("\"' "))
            continue
        m = re.match(r"[\"']?([\w.-]+)[\"']?:\s*(.*)$", s)
        if m:
            if m.group(1) == "input" and m.group(2).startswith("[") and current:
                current["input"] += [x.strip("\"' ") for x in m.group(2).strip("[]").split(",") if x.strip()]
            if not m.group(2):
                stack.append((indent, m.group(1)))
    return out


def dsh_catalog(problems):
    """按配置文件逐个列出，同名通道在不同 profile 里分开列。只取型号名和输入类型。"""
    models, defaults = [], []
    files = [("(全局)", DSH_HOME / "cordis.patch.yml")]
    files += [(f.parent.name, f) for f in sorted(DSH_HOME.glob("profiles/*/cordis.patch.yml"))]
    for profile, f in files:
        try:
            text = f.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            continue
        except Exception as e:
            problems.append(f"{profile} 读取失败（{type(e).__name__}）")
            continue
        block = dsh_entry(text, "llm-pi-ai")
        for provider, found in (dsh_models(block) if block else {}).items():
            models += [{"profile": profile, "provider": provider, "model": m["model"],
                        "declared_can_see_images": ("image" in m["input"]) if m["input"] else None} for m in found]
        d = dsh_entry(text, "agent-default-model") or ""
        p, mod = re.search(r"provider:\s*([^\s#]+)", d), re.search(r"\bmodel:\s*([^\s#]+)", d)
        if p and mod:
            defaults.append({"profile": profile, "provider": p.group(1).strip("\"'"), "model": mod.group(1).strip("\"'")})
    return models, defaults


def dsh_main(argv):
    if argv:
        sys.exit("dsh 下脚本只列名单。型号验证和派工用 dsh 内置工具，见 references/detect.md")
    problems = []
    models, defaults = dsh_catalog(problems)
    print(json.dumps({
        "dsh_home": str(DSH_HOME),
        "config_problems": problems,
        "default_models": defaults,
        "configured_models": models,
        "note": "只是候选名单，可能不全（内置通道、继承来的型号不在内），也可能含当前会话用不了的型号。以内置工具实测为准。",
    }, ensure_ascii=False, indent=1))


def selftest():
    global HOME
    m = mini_toml('model = "a"\nx = \'\'\'\nmodel = "假的"\n\'\'\'\n[model_providers."g.w"] # 注释\nbase_url = \'http://x/v1\'\n')
    assert m == {"model": "a", "model_providers": {"g.w": {"base_url": "http://x/v1"}}}, m
    assert models_url("https://h/v1/?api-version=1", {"a": "b"})[0] == "https://h/v1/models?api-version=1&a=b"
    assert "error" in provider_models({"base_url": "h/v1"}) and "明文" in provider_models(
        {"base_url": "http://gw.example/v1", "experimental_bearer_token": "t"})["error"]
    assert classify("ERROR: The 'x' model is not supported when using Codex")[1]
    reason, unusable = classify("ERROR: 401 x-api-key: SECRET123 rejected")
    assert "SECRET123" not in reason and not unusable
    assert "版本" in classify("error: unexpected argument '--zz' found")[0]
    assert words("Cannot see red.") != ["red"] and words("Red, blue.") == ["red", "blue"]
    with tempfile.TemporaryDirectory() as d:
        HOME = pathlib.Path(d)
        (HOME / "config.toml").write_text('model="a"\n[model_providers.g]\nbase_url="https://main/v1"\n')
        (HOME / "z.config.toml").write_text('[model_providers.g]\nbase_url="https://other/v1"\n')
        assert effective(None, [])[1]["model_providers"]["g"]["base_url"] == "https://main/v1"  # 没启用的 profile 不生效
        assert effective("z", [])[1]["model_providers"]["g"]["base_url"] == "https://other/v1"
    y = ('- id: llm-pi-ai\n  config:\n    providers:\n      gw:\n        apiKeyEnv: K\n        models:\n'
         '          - id: a\n            input:\n              - text\n              - image\n'
         '            reasoningEfforts:\n              low: low\n          - id: b\n            input: [text]\n'
         '      two:\n        models:\n          - id: c\n- id: other\n  config: {}\n')
    got = dsh_models(dsh_entry(y, "llm-pi-ai"))
    assert [(m["model"], m["input"]) for m in got["gw"]] == [("a", ["text", "image"]), ("b", ["text"])], got
    assert got["two"][0]["model"] == "c" and "other" not in dsh_entry(y, "llm-pi-ai")
    q = '- id: llm-pi-ai\n  config:\n    providers:\n      "gw":\n        models:\n          - id: a  # 注\n            input: [text, image] # 注\n'
    assert dsh_models(q) == {"gw": [{"model": "a", "input": ["text", "image"]}]}, dsh_models(q)
    print("ok")


def main(argv):
    for stream in (sys.stdout, sys.stderr):  # Windows 默认编码打不出中文
        getattr(stream, "reconfigure", lambda **_: None)(encoding="utf-8")
    if argv == ["--selftest"]:
        return selftest()
    if argv[:1] != ["--harness"] or argv[1:2] not in (["codex"], ["dsh"]):
        sys.exit(__doc__)
    harness, argv = argv[1], argv[2:]
    if harness == "dsh":
        return dsh_main(argv)
    profile = None
    if argv[:1] == ["--profile"] and len(argv) > 1:
        profile, argv = argv[1], argv[2:]
    if argv and (argv[0] != "--probe" or len(argv) < 2):
        sys.exit(__doc__)
    codex = shutil.which("codex")
    problems = []
    base, conf = effective(profile, problems)
    if argv:
        if not codex:
            sys.exit("找不到 codex 命令")
        flags = subprocess.run([codex, "exec", "--help"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
        for spec in argv[1:]:
            print(json.dumps(probe(codex, spec, profile, flags), ensure_ascii=False), flush=True)
        return
    print(json.dumps({
        "codex": codex or "找不到 codex 命令",
        "codex_home": str(HOME),
        "toml_parser": "完整" if toml_lib else "简易（可能漏读内联表和多行写法；用 Python 3.11+ 可完整解析）",
        "config_problems": problems,
        "profile": profile,
        "other_profiles": [p for p in profile_names(base) if p != profile],
        "builtin_catalog": catalog(codex) if codex else [],
        "configured_models": configured(conf, problems),
        "providers": {name: provider_models(p) for name, p in conf.get("model_providers", {}).items()},
    }, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main(sys.argv[1:])
