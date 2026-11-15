"""LangGraph checkpointer using bounded atomic files on the gateway's artifact store."""
import base64
from pathlib import Path
from threading import RLock

from langgraph.checkpoint.base import BaseCheckpointSaver, CheckpointTuple, WRITES_IDX_MAP
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from .agent_store import identifier, read, write, require


class FileSaver(BaseCheckpointSaver):
    def __init__(self, root):
        super().__init__(serde=JsonPlusSerializer(pickle_fallback=False))
        self.root = Path(root)
        self.mutex = RLock()

    def directory(self, config):
        c = config['configurable']
        require(c.get('checkpoint_ns', '') == '', 'Only root workflow checkpoints are supported')
        return self.root / identifier(c['thread_id'])

    def pack(self, value):
        kind, raw = self.serde.dumps_typed(value)
        return [kind, base64.b64encode(raw).decode()]

    def unpack(self, value):
        require(value[0] != 'pickle', 'Pickle checkpoints are forbidden')
        return self.serde.loads_typed((value[0], base64.b64decode(value[1], validate=True)))

    def get_tuple(self, config):
        with self.mutex:
            directory = self.directory(config)
            checkpoint_id = config['configurable'].get('checkpoint_id')
            if checkpoint_id:
                path = directory / (identifier(checkpoint_id) + '.json')
                if not path.exists(): return None
            else:
                files = sorted(directory.glob('*.json'))
                if not files: return None
                path = files[-1]
            d = read(path)
            return CheckpointTuple(d['config'], self.unpack(d['checkpoint']), self.unpack(d['metadata']),
                                   d['parent_config'], [(t, channel, self.unpack(v)) for t, channel, v, _ in d['writes']])

    def put(self, config, checkpoint, metadata, new_versions):
        with self.mutex:
            directory = self.directory(config)
            require(len(list(directory.glob('*.json'))) < 32, 'Checkpoint limit reached')
            result = {'configurable': {'thread_id': config['configurable']['thread_id'],
                                     'checkpoint_ns': '', 'checkpoint_id': checkpoint['id']}}
            parent = {'configurable': {k: config['configurable'][k] for k in ('thread_id','checkpoint_ns','checkpoint_id') if k in config['configurable']}}
            value = {'config': result, 'checkpoint': self.pack(checkpoint), 'metadata': self.pack(metadata),
                     'parent_config': parent if config['configurable'].get('checkpoint_id') else None, 'writes': []}
            write(directory / (identifier(checkpoint['id']) + '.json'), value)
            return result

    def put_writes(self, config, writes, task_id, task_path=''):
        with self.mutex:
            path = self.directory(config) / (identifier(config['configurable']['checkpoint_id']) + '.json')
            d = read(path)
            for index, (channel, value) in enumerate(writes):
                idx = WRITES_IDX_MAP.get(channel, index)
                prior = next((i for i, w in enumerate(d['writes']) if w[0] == task_id and w[3] == idx), None)
                if prior is not None:
                    if idx >= 0: continue
                    d['writes'].pop(prior)
                d['writes'].append([task_id, channel, self.pack(value), idx])
            write(path, d)

    def list(self, config, *, filter=None, before=None, limit=None):
        require(config is not None and not filter, 'Supply one thread; metadata filters are unsupported')
        files = sorted(self.directory(config).glob('*.json'), reverse=True)
        emitted = 0
        for path in files:
            if before and path.stem >= before['configurable']['checkpoint_id']: continue
            if limit is not None and emitted >= limit: break
            yield self.get_tuple({'configurable': {**config['configurable'], 'checkpoint_id': path.stem}})
            emitted += 1
