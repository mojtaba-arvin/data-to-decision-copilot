#!/usr/bin/env python3
"""Pre-tool branch-name guard shared by supported agent hosts."""
from __future__ import annotations
import argparse, json, re, shlex, subprocess, sys
from pathlib import Path
from typing import Any
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"scripts"))
from branch_name_policy import BranchPolicyError, load_branch_name_policy  # noqa: E402
def valid_name(name:str,repository_root:Path=ROOT)->bool:
    """Compatibility predicate backed by the resolved repository policy."""
    return load_branch_name_policy(repository_root).accepts(name)


def validate_requested_branch(name:str,repository_root:Path=ROOT)->tuple[bool,str|None]:
    try:
        policy=load_branch_name_policy(repository_root)
        accepted=policy.accepts(name)
    except BranchPolicyError as exc:
        return False,f"Could not safely load the target branch policy: {exc}. No branch was created."
    if accepted:return True,None
    return False,(
        f"{name!r} is rejected by {policy.source}. Use <type>/issue-N or "
        "<type>/issue-N-recovery-K; follow the target repository's branch naming "
        "policy and executable validator, deriving the type from the linked Issue title."
    )
MARKERS=("create_branch","createbranch","create_ref","createref","create_git_ref","creategitref")
def _ref_name(value:Any)->str|None:
    if not isinstance(value,str) or not value:return None
    if value.startswith("refs/heads/"):return value[len("refs/heads/"):]
    if value.startswith("refs/"):return None
    return value
def _find_name(value:Any)->tuple[bool,str|None]:
    if isinstance(value,dict):
        for key in ("branch_name","branchName","branch","ref"):
            if key in value:return True,_ref_name(value[key]) if key=="ref" else (value[key] if isinstance(value[key],str) and value[key] else None)
        for nested in value.values():
            present,name=_find_name(nested)
            if present:return present,name
    if isinstance(value,list):
        for nested in value:
            present,name=_find_name(nested)
            if present:return present,name
    return False,None
def _current_branch(cwd:str|None)->str|None:
    try:r=subprocess.run(["git","branch","--show-current"],cwd=cwd or None,capture_output=True,text=True,check=False,timeout=3)
    except (OSError,subprocess.TimeoutExpired):return None
    name=r.stdout.strip()
    return name if r.returncode==0 and name else None
def _shell_creation(command:str,cwd:str|None)->tuple[bool,str|None,str|None]:
    if not isinstance(command,str) or not command.strip():return False,None,None
    try:tokens=shlex.split(command,posix=True)
    except ValueError:
        if re.search(r"\bgit\s+(?:push|switch|checkout|branch)\b|git/refs",command):return True,None,"Could not safely parse the branch-creation command."
        return False,None,None
    for i,token in enumerate(tokens):
        if token!="git" or i+1>=len(tokens):continue
        sub=tokens[i+1:]
        if sub[0]=="switch":
            equals=next((x.split("=",1)[1] for x in sub[1:] if x.startswith("--create=")),None)
            if equals:return True,equals,None
            if any(x in ("-c","--create") for x in sub[1:]):
                j=next(j for j,x in enumerate(sub[1:],1) if x in ("-c","--create"))
                return (True,sub[j+1],None) if j+1<len(sub) else (True,None,"git switch -c did not provide a branch name.")
        if sub[0]=="checkout" and "-b" in sub[1:]:
            j=sub.index("-b")
            return (True,sub[j+1],None) if j+1<len(sub) else (True,None,"git checkout -b did not provide a branch name.")
        if sub[0]=="branch":
            if any(x in ("-d","-D","--delete","--list","-l","--show-current","-a","-r","-m","-M") for x in sub[1:]):continue
            if any(x in ("-c","-C","--copy") for x in sub[1:]):
                args=[x for x in sub[1:] if not x.startswith("-")]
                return (True,args[-1],None) if args else (True,None,"git branch --copy did not provide a destination branch.")
            args=[x for x in sub[1:] if not x.startswith("-")]
            if args:return True,args[0],None
        if sub[0]=="push":
            if any(x in ("--delete","-d") for x in sub[1:]):continue
            if "--all" in sub[1:] or "--mirror" in sub[1:]:
                return True,None,"A multi-branch push is blocked; push one validated branch at a time."
            if "--tags" in sub[1:] and len([x for x in sub[1:] if not x.startswith("-")]) <= 1:
                continue
            args=[];skip=False
            for x in sub[1:]:
                if skip:skip=False;continue
                if x in ("--repo","--receive-pack","--exec"):skip=True;continue
                if not x.startswith("-"):args.append(x)
            specs=args[1:] if args else []
            if not specs:
                current=_current_branch(cwd)
                return (True,current,None) if current else (True,None,"git push may create a branch, but the current branch name could not be determined.")
            names=[]
            for spec in specs:
                dest=spec.split(":",1)[1] if ":" in spec else spec
                if dest.startswith("+"):dest=dest[1:]
                if dest.startswith("refs/tags/"):continue
                if dest.startswith("refs/heads/"):dest=dest[len("refs/heads/"):]
                if dest=="HEAD":dest=_current_branch(cwd) or ""
                if dest:names.append(dest)
            if not names:return False,None,None
            if len(names)!=1:return True,None,"A multi-ref push cannot be safely validated as one branch creation."
            return True,names[0],None
    if "git/refs" in command and re.search(r"(?:--method\s+POST|-X\s+POST|--method=POST)",command,re.I):
        m=re.search(r"(?:-f|--field)\s+ref=(?:refs/heads/)?([^\s]+)|ref=(?:refs/heads/)?([^\s&]+)",command)
        if m:return True,next(g for g in m.groups() if g is not None),None
        return True,None,"GitHub API ref creation was detected, but its branch name could not be extracted safely."
    return False,None,None
def inspect_event(event:dict[str,Any])->tuple[bool,str|None,str|None]:
    tool=event.get("tool_name") or event.get("toolName")
    args=event.get("tool_input")
    if args is None:args=event.get("toolArgs",{})
    if not isinstance(tool,str):return True,None,"The pre-tool event did not identify its tool."
    normalized=tool.casefold()
    if any(marker in normalized for marker in MARKERS):
        present,name=_find_name(args)
        if not present:return True,None,"A branch/ref creation tool was called without an inspectable branch-name argument."
        if name is None:
            if isinstance(args,dict) and str(args.get("ref","")).startswith("refs/tags/"):return False,None,None
            return True,None,"The branch/ref argument is malformed or is not a refs/heads branch."
        return True,name,None
    if normalized in {"bash","powershell","terminal","shell","exec_command"}:
        command=args.get("command") if isinstance(args,dict) else None
        return _shell_creation(command,event.get("cwd"))
    return False,None,None
def _deny(host:str,reason:str)->dict[str,Any]:
    if host=="copilot":return {"permissionDecision":"deny","permissionDecisionReason":reason}
    return {"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":reason}}
def main()->int:
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument("--host",choices=("codex","copilot"),required=True);host=parser.parse_args().host
    try:
        event=json.load(sys.stdin)
        if not isinstance(event,dict):raise ValueError("hook input must be a JSON object")
    except (ValueError,json.JSONDecodeError) as exc:
        print(json.dumps(_deny(host,f"Branch policy hook could not inspect the tool request: {exc}")));return 0
    creation,name,error=inspect_event(event)
    if not creation:print("{}");return 0
    if error:print(json.dumps(_deny(host,f"Branch creation blocked: {error}")));return 0
    accepted,reason=validate_requested_branch(name or "",ROOT)
    if not accepted:
        print(json.dumps(_deny(host,f"Branch creation blocked: {reason}")));return 0
    print("{}");return 0
if __name__=="__main__":raise SystemExit(main())
