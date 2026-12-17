# Linux probe fixtures (real capture)

Captured from an Ubuntu 24.04 aarch64 guest on an Apple Silicon host
(macOS 15+, Lima virtual machine); the capture date and exact build numbers
are intentionally omitted. The stdout below was copied byte-for-byte.

- Guest: Ubuntu 24.04 LTS, kernel 6.8.x, aarch64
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
