/* Small statically linked model entry; source/build context stays on DW. */
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static const char *fixed[] = {
    "kv-server-entry", "--", "/usr/bin/timeout", "--kill-after=15s", "900",
    "vllm", "serve", "/models/snapshots/1cfa9a7208912126459214e8b04321603b3df60c",
    "--served-model-name", "omc-kv-qwen3-4b", "--uds", "/run/omc/backend.sock",
    "--dtype", "bfloat16", "--max-model-len", "2048", "--max-num-seqs", "1",
    "--max-num-batched-tokens", "512", "--enforce-eager", "--enable-prefix-caching",
    "--kv-cache-memory-bytes", "536870912", "--gpu-memory-utilization", "0.10"
};

int main(int argc, char **argv) {
    if (argc == 2 && strcmp(argv[1], "--self-check") == 0) {
        puts("{\"schema\":\"omc-kv-entry/1\",\"uid\":994,\"gid\":981,\"fixed_modes\":[\"baseline\",\"disk\"]}");
        return 0;
    }
    int check = argc > 1 && strcmp(argv[1], "--validate") == 0;
    int offset = check ? 2 : 1;
    int n = (int)(sizeof(fixed) / sizeof(fixed[0]));
    int supplied = argc - offset;
    if (supplied != n && supplied != n + 2) return 2;
    for (int i = 0; i < n; i++) if (strcmp(argv[offset+i], fixed[i]) != 0) return 2;
    if (supplied == n + 2 && (strcmp(argv[offset+n], "--kv-transfer-config") != 0 ||
            strcmp(argv[offset+n+1], "{\"kv_connector\":\"LMCacheConnectorV1\",\"kv_role\":\"kv_both\"}") != 0)) return 2;
    if (check) { puts("{\"valid\":true}"); return 0; }
    if (getuid() != 994 || getgid() != 981) return 126;
    umask(0007);
    alarm(0);
    execv(argv[offset+2], &argv[offset+2]);
    perror("fixed KV entry");
    return 127;
}
