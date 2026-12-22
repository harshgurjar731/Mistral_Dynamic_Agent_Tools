"""
Runner entrypoint — runs one step module on a list of cases (design §5.3.2).

A port of ``tool-service/app/synthesis/sandbox_runner.py``: one JSON request on
stdin, one result line on stdout prefixed with ``MARKER``, ``@@case <id>`` on
stderr while each case runs (so a timeout names the case that hung). It is the
same file in synthesis tests, dry runs, live runs and deployment packages, so
a step behaves the same everywhere (I5).

Request::

    {"source": "...",                 # the module text (or "module_path")
     "contract": "v3" | "v2" | null,   # null: decided from run()'s signature
     "cases": [{"id", "inputs", "repeat"}],
     "gateway": {"url", "token"} | null,
     "grant": {"O2C_DB.fetch_shipment": "read"},
     "mode": "live" | "copy" | "simulate" | "replay",
     "as_of": "2026-12-11T08:00:00Z", "seed": "…", "deadline_ms": 0,
     "limits": {"memory_mb": 512, "cpu_seconds": 20},
     "network_guard": true,           # process isolation only
     "legacy_internet": false}        # v2 only: public addresses allowed (a package's API code)

Contracts:

* **v3** ``run(inputs, ports)`` — I/O only through ``ports`` (``runner/ports``).
* **v2** ``run(**kwargs)`` — the legacy contract. It gets no gateway and no
  network at all, unless ``legacy_internet`` is set: then (process isolation)
  it may connect to public internet addresses only — never a private,
  loopback, link-local or cloud-metadata one. Deployment packages set it for
  old-style API activities until they are rebuilt as v3.

``network_guard`` (process isolation, where there is no network namespace)
refuses every outbound connection except to the gateway's host and port.
In a container the network namespace does that and the guard is off.

Standard library only: this file runs with nothing from the platform on its
path but the ``ports`` package next to it.
"""

import copy
import importlib.util
import inspect
import io
import json
import os
import sys
import tempfile
import time
import traceback
from contextlib import redirect_stdout
from urllib.parse import urlsplit

MARKER = "@@RUNNER_RESULT@@"
HERE = os.path.dirname(os.path.abspath(__file__))


# ── Limits and network ────────────────────────────────────────────────────


def _apply_limits(limits):
    try:
        import resource  # POSIX only
    except ImportError:
        return
    memory_mb = limits.get("memory_mb")
    cpu_seconds = limits.get("cpu_seconds")
    try:
        if memory_mb:
            cap = int(memory_mb) * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
        if cpu_seconds:
            resource.setrlimit(resource.RLIMIT_CPU, (int(cpu_seconds), int(cpu_seconds) + 1))
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
    except (ValueError, OSError):
        pass


def _public(address):
    import ipaddress

    try:
        ip = ipaddress.ip_address(str(address).split("%")[0])
    except ValueError:
        return False
    return ip.is_global and not ip.is_multicast


def _install_network_guard(gateway_url, public=False):
    """Only the gateway's (host, port) may be connected to; anything else raises OSError.
    With ``public`` (legacy code that calls APIs itself), any public internet
    address may be too, and nothing private.

    Returns a function that withdraws the gateway too (the legacy contract)."""
    import socket

    allowed = set()
    allowed_hosts = set()
    if gateway_url:
        parts = urlsplit(gateway_url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
        allowed_hosts.add(parts.hostname)
        try:
            for info in socket.getaddrinfo(parts.hostname, port):
                allowed.add((info[4][0], port))
        except OSError:
            pass
        allowed.add((parts.hostname, port))

    real_getaddrinfo = socket.getaddrinfo

    def _refuse(what):
        raise OSError(f"network access is blocked in the runner ({what}); "
                      f"reach systems through ports only")

    def guarded_getaddrinfo(host, *args, **kwargs):
        if host in allowed_hosts:
            return real_getaddrinfo(host, *args, **kwargs)
        if not public:
            _refuse(f"lookup of {host}")
        # Only the public answers: a name that resolves to a private address is refused.
        found = [i for i in real_getaddrinfo(host, *args, **kwargs) if _public(i[4][0])]
        if not found:
            _refuse(f"{host} is not a public internet address")
        return found

    def _permitted(address):
        if not isinstance(address, tuple):
            return False
        if (address[0], address[1]) in allowed:
            return True
        if not public:
            return False
        if _public(address[0]):
            return True
        try:   # a name given to connect(): every address it resolves to must be public
            answers = real_getaddrinfo(address[0], address[1])
        except OSError:
            return False
        return bool(answers) and all(_public(i[4][0]) for i in answers)

    class GuardedSocket(socket.socket):
        def connect(self, address):
            if not _permitted(address):
                _refuse(f"connect to {address!r}")
            return super().connect(address)

        def connect_ex(self, address):
            if not _permitted(address):
                _refuse(f"connect to {address!r}")
            return super().connect_ex(address)

        def sendto(self, *args):
            _refuse("datagram")

    socket.socket = GuardedSocket
    socket.getaddrinfo = guarded_getaddrinfo

    def revoke():
        allowed.clear()
        allowed_hosts.clear()

    return revoke


# ── Running ───────────────────────────────────────────────────────────────


def _emit(payload):
    sys.__stdout__.write(MARKER + json.dumps(payload, default=repr) + "\n")
    sys.__stdout__.flush()


def _dumps_or_none(value):
    try:
        return json.dumps(value, sort_keys=True), None
    except (TypeError, ValueError) as e:
        return None, str(e)


def _contract_of(run, declared):
    if declared in ("v2", "v3"):
        return declared
    try:
        params = list(inspect.signature(run).parameters.values())
    except (TypeError, ValueError):
        return "v2"
    names = [p.name for p in params]
    positional = [p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    return "v3" if "ports" in names or len(positional) == 2 else "v2"


def _ports_for(request, case_id):
    from ports import Ports

    gateway = request.get("gateway") or {}
    return Ports(gateway_url=gateway.get("url"), token=gateway.get("token"),
                 grant=request.get("grant") or {}, mode=str(request.get("mode") or "live"),
                 as_of=request.get("as_of"), seed=f"{request.get('seed') or ''}:{case_id}",
                 deadline_ms=int(request.get("deadline_ms") or 0))


def _invoke(run, contract, inputs, request, case_id):
    captured = io.StringIO()
    ports = _ports_for(request, case_id) if contract == "v3" else None
    started = time.monotonic()
    try:
        with redirect_stdout(captured):
            if contract == "v3":
                result = run(copy.deepcopy(inputs), ports)
            else:
                result = run(**copy.deepcopy(inputs))
        out = {"raised": False, "result": result}
    except BaseException as e:  # noqa: BLE001 — SystemExit included on purpose
        out = {"raised": True, "exception": f"{type(e).__name__}: {e}",
               "traceback": traceback.format_exc()[-6000:],
               "port_usage_error": type(e).__name__ == "PortUsageError"}
    out["stdout"] = captured.getvalue()[-2000:]
    out["ms"] = int((time.monotonic() - started) * 1000)
    out["ports_calls"] = list(ports.calls) if ports else []
    out["provenance"] = ports.provenance() if ports else None
    out["logs"] = list(ports.log.lines) if ports else []
    return out


def _load(request):
    module_path = request.get("module_path")
    if not module_path:
        workdir = tempfile.mkdtemp(prefix="step_")
        module_path = os.path.join(workdir, "step_module.py")
        with open(module_path, "w", encoding="utf-8") as f:
            f.write(request.get("source") or "")
        try:
            os.chmod(module_path, 0o444)
        except OSError:
            pass
    spec = importlib.util.spec_from_file_location("step_module", module_path)
    module = importlib.util.module_from_spec(spec)
    with redirect_stdout(io.StringIO()):
        spec.loader.exec_module(module)
    return module


def _main():
    request = json.loads(sys.stdin.read())
    if HERE not in sys.path:
        sys.path.insert(0, HERE)          # the ports package next to this file
    import ports  # noqa: F401 — loaded before the guard and before the module

    _apply_limits(request.get("limits") or {})
    revoke = None
    legacy_internet = bool(request.get("legacy_internet")) and request.get("contract") == "v2"
    if request.get("network_guard"):
        revoke = _install_network_guard((request.get("gateway") or {}).get("url")
                                        if request.get("contract") != "v2" else None,
                                        public=legacy_internet)

    try:
        module = _load(request)
    except BaseException as e:  # noqa: BLE001
        _emit({"phase": "import", "ok": False, "error": f"{type(e).__name__}: {e}",
               "traceback": traceback.format_exc()[-6000:]})
        return

    run = getattr(module, "run", None)
    if not callable(run):
        _emit({"phase": "import", "ok": False, "error": "The module has no callable named `run`.",
               "traceback": ""})
        return
    contract = _contract_of(run, request.get("contract"))
    if contract == "v2":
        request = {**request, "gateway": None}   # the legacy contract never reaches a system
        if revoke is not None and not legacy_internet:
            revoke()

    results = []
    for case in request.get("cases") or []:
        sys.stderr.write(f"@@case {case['id']}\n")
        sys.stderr.flush()
        inputs = dict(case.get("inputs") or case.get("kwargs") or {})
        outcome = _invoke(run, contract, inputs, request, case["id"])
        entry = {"id": case["id"], "raised": outcome["raised"], "stdout": outcome["stdout"],
                 "ms": outcome["ms"], "ports_calls": outcome["ports_calls"],
                 "provenance": outcome["provenance"], "logs": outcome["logs"]}
        if outcome["raised"]:
            entry["exception"] = outcome["exception"]
            entry["traceback"] = outcome["traceback"]
            entry["port_usage_error"] = outcome["port_usage_error"]
        else:
            dumped, error = _dumps_or_none(outcome["result"])
            entry["serialisable"] = error is None
            entry["serialise_error"] = error
            entry["result"] = json.loads(dumped) if dumped is not None else repr(outcome["result"])[:2000]
            if case.get("repeat") and dumped is not None:
                again = _invoke(run, contract, inputs, request, case["id"])
                if again["raised"]:
                    entry["repeat_equal"] = False
                    entry["repeat_detail"] = "raised on the second identical call: " + again["exception"]
                else:
                    second, _ = _dumps_or_none(again["result"])
                    entry["repeat_equal"] = second == dumped
                    if second != dumped:
                        entry["repeat_detail"] = ("a second identical call returned a different result: "
                                                  + (second or repr(again["result"]))[:600])
        results.append(entry)

    _emit({"phase": "cases", "ok": True, "contract": contract, "results": results})


if __name__ == "__main__":
    try:
        _main()
    except BaseException as e:  # noqa: BLE001 — a runner bug, reported as ours
        _emit({"phase": "runner", "ok": False, "error": f"{type(e).__name__}: {e}",
               "traceback": traceback.format_exc()[-6000:]})
