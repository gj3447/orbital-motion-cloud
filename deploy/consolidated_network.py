#!/usr/bin/env python3
"""Preserve migrated LAN addresses and restrict compatibility Tailscale proxies.

Only the named nftables table and explicitly registered addresses are managed.
The original host firewall, main Tailscale instance and default route stay owned
by their existing services.
"""
import ipaddress
import json
from pathlib import Path
import pwd
import subprocess


def persist(addresses, root=Path('/etc/systemd/network')):
    """Let systemd-networkd own the addresses, so restarting it keeps them.

    networkd removes addresses it does not manage when it reconfigures a link.
    On 2026-11-14 an unattended upgrade restarted it and every address added
    only with `ip address` disappeared until this unit was reloaded by hand.
    """
    status = subprocess.run(['networkctl','--json=short','status','eth0'],capture_output=True,text=True)
    source = json.loads(status.stdout).get('NetworkFile') if status.returncode == 0 else None
    if not source:
        return False
    path = root/(Path(source).name+'.d')/'50-omc-consolidated.conf'
    body = '# Managed by omc_consolidated_network.py\n'+''.join(f'[Address]\nAddress={addr}/24\n' for addr in addresses)
    if path.exists() and path.read_text() == body:
        return False
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(body)
    subprocess.run(['networkctl','reload'],check=True)
    return True


def apply(config):
    addresses = config['addresses']
    for addr in addresses:
        assert ipaddress.ip_address(addr) in ipaddress.ip_network('192.168.0.0/24')
        assert addr not in ['192.168.0.2','192.168.0.24','192.168.0.25','192.168.0.32','192.168.0.34']
    # Install access rules before making any new address reachable.
    rules = ['table inet omc_consolidated {', 'chain ingress { type filter hook prerouting priority -200; policy accept;']
    for addr, ports in addresses.items():
        for port in ports:
            assert isinstance(port, int) and 1 <= port <= 65535
        if addr == '192.168.0.31':
            rules.append('ip saddr { 192.168.0.2, 192.168.0.32, 192.168.0.81 } ip daddr 192.168.0.31 tcp dport 18087 accept')
        elif addr == '192.168.0.35':
            rules.append('ip saddr 192.168.0.81 ip daddr 192.168.0.35 tcp dport 22 accept')
        else:
            rules.append(f'ip daddr {addr} tcp dport {{ '+', '.join(map(str,ports))+' } accept')
            rules.append(f'ip daddr {addr} ip protocol icmp accept')
        rules.append(f'ip daddr {addr} drop')
    rules += ['}', 'chain proxy_egress { type filter hook output priority -10; policy accept;']
    for name, targets in config.get('tailscale', {}).items():
        uid = pwd.getpwnam('omctail-'+name).pw_uid
        # Userspace Tailscale otherwise forwards unspecified ports to loopback.
        # Permit only the old guest's registered application endpoints.
        rules.append(f'meta skuid {uid} ip daddr 127.0.0.53 udp dport 53 accept')
        rules.append(f'meta skuid {uid} ip daddr 127.0.0.53 tcp dport 53 accept')
        for target in targets.values():
            addr, port = target.rsplit(':',1)
            ipaddress.ip_address(addr)
            assert 1 <= int(port) <= 65535
            rules.append(f'meta skuid {uid} ip daddr {addr} tcp dport {port} accept')
        rules.append(f'meta skuid {uid} oifname "lo" reject')
    rules += ['}', '}']
    exists = subprocess.run(['nft','list','table','inet','omc_consolidated'],capture_output=True).returncode == 0
    body = ('delete table inet omc_consolidated\n' if exists else '') + '\n'.join(rules)+'\n'
    subprocess.run(['nft','--check','-f','-'],input=body,text=True,check=True)
    subprocess.run(['nft','-f','-'],input=body,text=True,check=True)
    persist(addresses)
    for addr in addresses:
        subprocess.run(['ip','address','replace',addr+'/24','dev','eth0'],check=True)
        subprocess.run(['arping','-U','-c','2','-I','eth0',addr],stdout=subprocess.DEVNULL,check=True,timeout=8)


if __name__ == '__main__':
    apply(json.loads(Path('/etc/omc-consolidated-network.json').read_text()))
