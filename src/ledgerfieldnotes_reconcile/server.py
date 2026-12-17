"""Local, no-network stdio MCP server: the protocol, and the tools this edition ships."""
import importlib
import importlib.util
from importlib import metadata
import json
from pathlib import Path
import sys

MESSAGE_MAX = 8*1_048_576  # one JSON-RPC line: room for two 1 MiB CSV texts, JSON-escaped
SUPPORTED = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
# The tool modules, in the order tools/list shows them. The free edition ships without files_tool.
TOOL_MODULES = ("files_tool", "text_tool")

def installed_tools():
    """The tool modules this edition ships."""
    return [importlib.import_module(f"{__package__}.{name}") for name in TOOL_MODULES
            if importlib.util.find_spec(f"{__package__}.{name}") is not None]

def identity():
    """serverInfo: the name and version of the installed package this file belongs to (each edition has its own)."""
    here=Path(__file__).resolve()
    for dist in metadata.distributions():
        if any(f.parts[:1]==(__package__,) and f.name==here.name and Path(dist.locate_file(f)).resolve()==here
               for f in dist.files or ()):
            return {"name":dist.metadata["Name"],"version":dist.version}
    return {"name":__package__,"version":"unknown"}

def main():
    tools=installed_tools()
    handlers={tool.TOOL["name"]:tool.invoke for tool in tools}
    b=sys.stdin.buffer
    state="new"
    def write(x):
        sys.stdout.write(json.dumps(x,separators=(",",":"),ensure_ascii=True)+"\n")
        sys.stdout.flush()
    def error(i,c,msg):
        write({"jsonrpc":"2.0","id":i,"error":{"code":c,"message":msg}})
    while line:=b.readline(MESSAGE_MAX+1):
        if len(line)>MESSAGE_MAX:
            while line and not line.endswith(b"\n"):line=b.readline(MESSAGE_MAX+1)
            error(None,-32700,"Message over transport size limit")
            continue
        try: m=json.loads(line)
        except (ValueError,UnicodeError,RecursionError):  # RecursionError: brackets nested too deep
            error(None,-32700,"Parse error");continue
        if not isinstance(m,dict) or m.get("jsonrpc")!="2.0" or not isinstance(m.get("method"),str):
            error(None,-32600,"Invalid request");continue
        op=m["method"];p=m.get("params",{})
        if "id" not in m:
            if op=="notifications/initialized" and state=="initializing":state="ready"
            continue
        i=m["id"]
        if not isinstance(i,(int,str)) or isinstance(i,bool):
            error(None,-32600,"Invalid request id");continue
        if not isinstance(p,dict):
            error(i,-32602,"Invalid params");continue
        if op=="initialize" and state=="new":
            if not isinstance(p.get("protocolVersion"),str):
                error(i,-32602,"Missing protocolVersion");continue
            version=p["protocolVersion"] if p["protocolVersion"] in SUPPORTED else SUPPORTED[0]
            result={"protocolVersion":version,"capabilities":{"tools":{}},"serverInfo":identity()}
            state="initializing"
        elif op=="ping":result={}
        elif state!="ready":error(i,-32000,"Server not initialized");continue
        elif op=="tools/list":result={"tools":[tool.TOOL for tool in tools]}
        elif op=="tools/call":
            name=p.get("name")
            handler=handlers.get(name) if isinstance(name,str) else None
            if handler is None:error(i,-32602,"Unknown tool");continue
            try:result=handler(p.get("arguments"))
            except Exception:  # an unforeseen failure costs this one answer, never the server
                error(i,-32603,"Internal error");continue
        else:error(i,-32601,"Method not found");continue
        write({"jsonrpc":"2.0","id":i,"result":result})
if __name__=="__main__":
    main()
