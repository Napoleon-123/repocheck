# Linux probe fixtures (real capture)

Captured on 2026-12-13 from a Lima guest, not synthesized:

- Host: Apple M3 (arm64), macOS 26
- Guest: Ubuntu 24.04.5 LTS, kernel `6.8.0-147-generic`, aarch64
- Commands (stdout copied byte-for-byte):

```sh
cat /etc/os-release
cat /proc/cpuinfo
cat /proc/meminfo
ldd --version
nvidia-smi --query-gpu=name,memory.total,memory.free,driver_version \
  --format=csv,noheader,nounits   # exit 127, command not found -> empty file
```

Notes for the test that consumes these files:

- The guest has no NVIDIA driver, so `nvidia-smi.txt` is empty on purpose.
- arm64 `/proc/cpuinfo` has no `model name` / `cpu cores` / `siblings` keys; it
  lists four `processor` blocks. This is the portability fact the fixture locks.
- `ldd` is glibc 2.39 from the Ubuntu archive, not a musl host.
