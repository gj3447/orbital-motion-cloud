"""Dependency-light entry point for the installed agent runtime."""
import hashlib
import json
import os
from pathlib import Path
import sys
from .agent_store import read, require

ROOT = Path(__file__).resolve().parents[1]
INSTALL = ROOT / '.local/agents/install.json'


def runtime():
    value = read(INSTALL)
    require(value['schema'] == 'omc-agent-install/1' and value['status'] == 'SDK_READY', 'Install agent SDKs first')
    for name, key in [('agent-requirements.in','requirements_sha256'), ('agent-requirements.lock','lock_sha256')]:
        require(hashlib.sha256((ROOT/'deploy'/name).read_bytes()).hexdigest() == value[key], 'Agent dependency lock changed; reinstall')
    require(Path(value['python']).is_file(), 'Installed interpreter missing')
    return value


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv == ['--help']:
        print('omc agents catalog | inspect | run --question TEXT [--run-id ID] [--resume] | show ID | task ROLE ID | cancel ROLE ID | graph check|query|export|replay [options] | serve --role observer|reviewer\nUse omc agents COMMAND --help for options. SDK install: deploy/install_agent_tools.py')
        return 0
    try:
        if argv[0] == 'graph':
            os.execvp('node', ['node', str(ROOT/'scripts/agent_runtime_graph.mjs'), *argv[1:]])
        if argv[0] == 'catalog':
            from .ops import discover
            value = read(INSTALL) if INSTALL.exists() else {'status': 'NOT_INSTALLED'}
            print(json.dumps({'schema': 'omc-agent-catalog/1', 'runtime': value,
                'agents': ['omca:agent:coordinator','omca:agent:observer','omca:agent:reviewer'],
                'adapters': ['ops.inspect','ops.catalog','ops.memory.status','ops.query.up'],
                'effect_scope': 'READ_ONLY', 'operations': discover(),
                'graph_contract': 'graph/agent-runtime-contract.json'},ensure_ascii=False,indent=2))
            return 0
        value = runtime()
        env = os.environ.copy()
        env.update({'LANGSMITH_TRACING':'false', 'LANGCHAIN_TRACING_V2':'false', 'PYTHONDONTWRITEBYTECODE':'1'})
        os.chdir(ROOT)
        os.execve(value['python'], [value['python'], '-m', 'scripts.agent_runtime', *argv], env)
    except (OSError, ValueError, KeyError) as e:
        print(json.dumps({'status':'REJECTED','reason':str(e)}))
        return 2
