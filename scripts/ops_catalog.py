"""Public tool identities and bounded CLI discovery for OMC operations."""

TOOLS = {
    'prometheus': ('prometheus/prometheus', ['prometheus', 'promtool'], 'Time-series queries and monitoring', 'https://prometheus.io/docs/'),
    'grafana': ('grafana/grafana', ['grafana'], 'Dashboards and health API', 'https://grafana.com/docs/grafana/latest/'),
    'node-exporter': ('prometheus/node_exporter', ['node_exporter'], 'Linux host metrics', 'https://prometheus.io/docs/guides/node-exporter/'),
    'blackbox-exporter': ('prometheus/blackbox_exporter', ['blackbox_exporter'], 'Endpoint probes, not bandwidth admission', 'https://github.com/prometheus/blackbox_exporter'),
    'cadvisor': ('google/cadvisor', ['cadvisor'], 'Container metrics; runtime access required', 'https://github.com/google/cadvisor'),
    'haproxy': ('haproxy/haproxy', ['haproxy'], 'HTTP/TCP routing and runtime weights', 'https://docs.haproxy.org/'),
    'netdata': ('netdata/netdata', ['netdata', 'netdatacli'], 'Host diagnostics; overlaps node-exporter', 'https://learn.netdata.cloud/'),
    'dcgm': ('NVIDIA/DCGM', ['dcgmi'], 'NVIDIA GPU diagnostics; supported driver/device required', 'https://docs.nvidia.com/datacenter/dcgm/latest/'),
    'dcgm-exporter': ('NVIDIA/dcgm-exporter', ['dcgm-exporter'], 'DCGM metrics; DCGM runtime required', 'https://github.com/NVIDIA/dcgm-exporter'),
    'ray': ('ray-project/ray', ['ray'], 'Python task/actor scheduling; registered cluster required', 'https://docs.ray.io/en/latest/'),
    'nomad': ('hashicorp/nomad', ['nomad'], 'Service/batch scheduling; registered cluster required', 'https://developer.hashicorp.com/nomad/docs'),
    'kubernetes': ('kubernetes/kubernetes', ['kubectl'], 'Kubernetes CLI; explicit kubeconfig required', 'https://kubernetes.io/docs/'),
    'helm': ('helm/helm', ['helm'], 'Kubernetes package CLI; explicit cluster required', 'https://helm.sh/docs/'),
    'descheduler': ('kubernetes-sigs/descheduler', [], 'Kubernetes eviction controller; source/chart, not process migration', 'https://github.com/kubernetes-sigs/descheduler'),
    'dynamo': ('ai-dynamo/dynamo', [], 'LLM cache/load-aware routing; GPU worker integration required', 'https://docs.nvidia.com/dynamo/'),
    'llm-d': ('llm-d/llm-d', [], 'Kubernetes LLM routing and serving', 'https://llm-d.ai/docs/architecture'),
}


def catalog():
    return [{'id': key, 'repository': 'https://github.com/' + row[0],
             'executables': row[1], 'purpose': row[2], 'docs': row[3]}
            for key, row in TOOLS.items()]
