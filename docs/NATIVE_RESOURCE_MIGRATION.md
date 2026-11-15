# DW–METAHUMO native resource migration

Status: **CONVERTED_WITH_OBSERVATION_LIMITS**, updated 2026-10-20. This is an implementation and operational
verification record, not a new persona/identity claim or a research conclusion.

2026-11-11 scoped exception: the user authorized fixed-commit HOH/HOH-Engine CI
inputs and their runner on DGX. The separate `omc-hoh-ci` account is bounded to
4 GiB RAM, four CPU-equivalents, one concurrent job and one hour. See
[the approval, implementation and real execution](PROGRAM_LAUNCH.md).
This does not relax the existing signed resource endpoint below, transfer
credentials, or authorize source execution on other METAHUMO nodes.

The user requires source code to remain with Dimension Walker and authorized
continuing the complete transition. DW retains source, Git, build context and
SSH/signing private keys. METAHUMO receives signed native executables, public
trust keys, owner policy and bounded task data. Root-owned policy can revoke new
work; status/cancellation remain available. Query grants and execution grants
remain independent.

The loop is observe → implement → verify refusal/failure cases → verify the real
host → switch the owner route → retire obsolete copies → observe again. Passing
unit tests or installing a binary alone does not establish full completion.

## Operating boundary

- Dedicated `omc-worker` UID 994 on Dell and DGX, no Docker/sudo supplementary
  groups, root-owned SSH forced native command and public policy, private state.
  SSH `id` is rejected as an invalid signed request. Private keys remain on DW.
- Worker systemd limits: MemoryMax 1 GiB, MemoryHigh 768 MiB, MemorySwapMax 0,
  CPUQuota 100%, TasksMax 16, RuntimeMaxSec 30 and KillMode control-group.
  `NoNewPrivileges`, `ProtectHome`, strict system protection and inaccessible
  `/mnt`, `/media`, `/data`, `/srv`, `/opt` isolate the task from host source trees.
  The enclosing user slice has separate aggregate limits.
- Only fixed GPU-buffer, corpus-audit and model-proposal templates are admitted.
  Signed requests bind host, exact ELF digest, nonce and <=30-second expiry.
  Owner/template/source drift and replay fail closed. Durable start intent and
  invocation fencing prevent duplicate launch and cancellation of another run.
- DGX container inspection occurs in the controller before/after a proposal;
  the worker never receives the Docker socket. The running replacement model
  container was re-registered after exact model/image/port/GPU checks, without
  restarting or changing a container. The owner evidence is
  `data/resource-orchestration/native-model-registration-35a501224830dea2cf1d2f8dbf625bdcd98b8ff9e38b33a0a79a73617ac17d09.json`.
- Corpus egress validates exact document rows/digests before signing and again
  in native admission. Source/build/key/archive locators are rejected. This is
  an application data contract, not a general content-classification system.
  Off-host libp2p serving accepts validated document corpus only; source-bearing
  research snapshots remain DW loopback artifacts.

## Completed cutover evidence

The production broker and fleet use signed native RPC for Dell/DGX with no
Python fallback. New allocations retain actual ELF bytes as `FILE_BYTES`; old
`CANONICAL_JSON` source-bundle evidence keeps its historical meaning.

The first production canary pass succeeded and released all reservations:

| Template | Broker job |
|---|---|
| Dell GPU | `job-2aff277c556741d2b12b0c14942d9d06` |
| DGX GPU | `job-1e510d0a7b3449c9a18c384243efccf7` |
| DGX corpus | `job-6ab10e1f7f8d42c3920de68626f9da0b` |
| DGX proposal | `job-5fd60b1ab3a94160914622ec5e2fe3bb` |

Dell retained its VERIFIED → explicit commit contract. Dedicated-account GPU,
Unicode/emoji corpus and model-proposal tests also succeeded before this pass.
These jobs used the prior native release; they do not prove later releases.

Known legacy `.cache/metahumotonic-resource` sources, backup copies and bytecode
were archived byte-for-byte on DW and removed only after native broker success,
no active reservation/process and all old runs reconciled:

| Host | Python source | Bytecode | Preserved run/JSON records |
|---|---:|---:|---:|
| Dell | 13 | 4 | 4 |
| DGX | 10 | 3 | 53 |

Post-removal bounded inventory through depth 4 found no `.py`, `.pyc`, `.zip` or
`.git` in those legacy state roots. This does not claim that unrelated owners'
repositories have been deleted. Exact receipts and original bytes are private
DW artifacts under `.cache/native-resource/<host>/retirement.json` and
`retired-sources/`.

## Current release verification

The current signed native release adds owner-granted network diagnostics and the
data egress checks. Installed and published after native observation/capability
checks:

- Dell: `88c228e530bed9ac5d7976d07977403f29fd1a5d6b56af3f425740f76f7cb16b`.
- DGX: `214fbdff1470c75076c5f143379a39cc17bad11a9366d6ece888f6a1f4e9470b`.

DW build/test run `b1ea67de8bbb4869a34332087998cceb` passed Rust/P2P/native
protocol checks and cross-built ARM for the observed DGX glibc. Real libp2p
transfer and off-host source refusal passed 18 checks in managed run
`169dcd1705904164b7f269f0ad168e8b`. These are bounded verification observations.

Network diagnostics require a separate root-owned grant fixing the exact LAN
interface/local/peer pair. The former SHAKE-256 generator matches the native
OpenSSL implementation. NIC counters/routes and direct TCP payloads use signed
RPC. SSH throughput now uses JSON hex framing and DW signing, so its new
`DW_SIGN_SSH_JSON_HEX_GENERATED_BYTES_V2` definition is separate from historical
raw-stream V1 timings. Neither establishes physical link capacity.

Memory collection uses native RPC for the two workers and installed utilities
for other hosts. Auxiliary fleet observations no longer transfer project Python
or PowerShell probes; unobserved namespace/CPU/topology fields remain unknown.
DW control-plane probes remain with their existing infrastructure owner.
The W model adapter sends only the five requested semantic fields via installed
curl to its existing fixed local model endpoint. Its byte acknowledgment does
not certify model comprehension; historical pilot measurements are unchanged.

The final deployed release passed all four production broker templates:

| Template | Current-release broker job |
|---|---|
| Dell GPU | `job-c66450e9d5f847cb94ab20e3f5bd5489` |
| DGX GPU | `job-44d1c37a93424657950dac3ee8534290` |
| DGX corpus | `job-588dcfa5b69c432f8e9b924f09f83957` |
| DGX proposal | `job-f0c2d50d0a3d4aaf86997d53b3f52a99` |

All ended SUCCEEDED with reservations released and exact current ELF evidence.
Dell still required explicit commit after VERIFIED. Real model cancellation
`native-cancel-daae5fcd7e316b69` changed CANCEL_REQUESTED → CANCELLED with empty
cgroup/confirmed termination. A separate idempotent retry preserved its original
invocation. Actual root-policy revocation rejected new start and diagnostic
requests while status/cancel remained available; the prior enabled policy was
restored at revision 6. Worker writes to policy/public key/authorized_keys and
the Docker socket were denied, with no supplementary group privilege.

Actual current-release checks also verified:

- Signed direct TCP, 1 MiB in each direction, with matching payload hashes,
  granted route and NIC identity (`native-network-pair.json`). Counter-window
  overlap remains UNKNOWN; this does not establish physical link capacity.
- Signed SSH V2 profiles in both directions (`native-ssh-profiles.json`). The
  measured signed/hex-framed path is distinct from historical V1 raw transport.
- The installed curl model adapter returned the requested four bounded semantic
  fields from the existing model service (`native-model-http.json`).
- Retained legacy task data referenced document/source-record locators, with no
  project-code locator found in the bounded audit (`retained-data-audit.json`).
- Installed-utility fleet observation on airo, Mac mini, MacBook and Windows.
  The 2026-10-19 check failed on the selected Jetson/office-DGX routes. That
  was insufficient to conclude that the hosts were unreachable. On 2026-10-20,
  both native utility observations succeeded through Dell’s target SSH aliases;
  the route correction below supersedes that observation gap.

Regression evidence: 240 OMC rebalance tests; 18 real libp2p tests; 4 P2P and
17 resource Rust unit tests; native signed-protocol integration; fleet, adapter,
installer, retirement and receipt checks. The final owner integration on latest
upstream ran 311 resource tests successfully (37 opt-in/environment cases
skipped), plus 39 fleet and 20 development tests. Explicit live checks above
were run separately, not inferred from skipped tests.

The deployed owner checkout passed full render/check (121 repositories,
11,024 nodes, 22,640 edges). Latest private upstream `7a2d4bd` has an existing
personal-library snapshot whose apostles registry digest is stale. Its unchanged
upstream source, registry, pointer and snapshot bytes reproduce the same full
render failure in isolation. This is recorded as a baseline failure, not a
passing check, and unrelated personal source/canon was not recaptured or edited.

Completion scope is OMC's owned execution, observation and data-egress paths
and the broker/fleet adapters they use. Existing DW reference implementations
and source archives remain on DW. Other owners' repositories and general
storage/Windows proof utilities are outside this migration. Those utilities
are not fallback paths for the converted OMC routes. Unrelated permanent query-gate deployment, general GPU scheduling and HSWM W
learning are not claimed complete. Auxiliary host access is now verified below;
it does not grant execution or prove enclosing cgroup limits.

## Operational records

Private candidate registrations, keys, immutable releases and receipts stay in
`.cache/native-resource/` (gitignored). Upgrades hold the common broker lock,
verify before publishing registration, preserve owner revocation and record an
incomplete stage on failure. An initial upgrade verifier read the UID from the
wrong capability field; it stopped before publishing. Correcting it to
`native_boundary.runtime_uid` and rerunning completed the publication.

Builds use managed scratch and DW-only toolchains. No unrelated lease or owner
workload is removed to obtain capacity. Worker user-namespace root ownership is
checked against the exact admitted UID map and controller policy digest, while
host-side RPC continues to require actual root ownership.

The final readback (`final-audit.json`) reconfirmed UID 994, enabled owner policy,
all aggregate slice limits, no privileged supplementary groups and denial of
writes to root trust files/Docker socket on both workers. The initial Dell
permission-check helper lacked SETGID and refused; the successful check used a
fixed installed utility with the exact worker UID/GID, without granting that
capability to the runtime.

The long-running DW dashboard still held pre-transition Python imports and its
resource status endpoint returned 503. After confirming no active chat request,
the existing service was restarted. Resource/fleet status and the owner document
returned HTTP 200; `.git/config` and native endpoint registration remained 404,
with zero active broker reservations (`owner-http-verification.json`). Observe
and dispatch timers retain their installed resource limits and successful runs.

The owner integration was published as private additive main commit
[`78f446e`](https://github.com/gj3447/the-great-flow/commit/78f446ec0eb00cbf49d78248ec3703b33935d8f3),
merging only this migration's 23 source/input/test files onto the 65 newer
upstream commits. Existing model-monitor and REA functionality was preserved.
Generated views and private runtime state/keys were excluded. The deployed
shared checkout and its unrelated work were preserved, rather than rebased
across those unrelated upstream changes; `owner-latest.json` pins the source
comparison, focused test logs and baseline failure.

## 2026-10-20: Dell gateway route correction

The user identified delltower as the working gateway. Read-only hostname checks
and both installed-utility collectors now succeed using:

- Jetson: `ssh delltower ssh jetson-table hostname` → `airobotics-1`, 8 logical
  CPUs, 16,255,959,040 bytes total RAM.
- Office DGX: `ssh delltower ssh dgx-office hostname` → `i2b-llm-no1`, 20 logical
  CPUs, 130,596,884,480 bytes total RAM and NVIDIA GB10. Dell's target alias
  includes `ProxyJump dp-10g`; the old dev-01 route stopped one hop too early.

The owner inventory now uses its existing `ssh-hop` route for these two stable
host UIDs. OMC memory collection supports an optional `ssh_via` gateway and both
private host entries select delltower. Target aliases resolve on Dell, preserving
its registered additional hop and existing authentication. No keys or project
programs are copied. The earlier blanket “unreachable” conclusion is withdrawn;
these are timestamped observations, not a guarantee of continuous availability.
The updated native audit's `auxiliary_route_correction` contains both actual
collector results. Unsupported Jetson GPU metrics and unobserved process/cgroup
scope remain unknown.
