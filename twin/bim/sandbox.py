"""H16 (BIM-H04): the operating-system boundary of the BIM worker — what an UNPRIVILEGED process can do for itself.

The worker (twin/bim/worker.py `_child`) calls `enter(cfg)` before it reads a byte of the upload. In order:

  rlimits      RLIMIT_CORE 0, RLIMIT_NOFILE, RLIMIT_CPU (the pipeline's total budget: a CPU quota, not a wall clock),
               RLIMIT_FSIZE (the output limit; SIGXFSZ ignored so an oversized write fails with EFBIG), nice +10.
               (RLIMIT_AS is set by the boot line before anything is imported.)
  namespaces   unshare(user | pid | net | mount | ipc | uts) and ONE fork: the worker proper is process 1 of a PID
               namespace (it can name — signal, trace, read /proc of — no process of the host, and when it ends the
               kernel kills everything that was ever started in the namespace), in a network namespace that has no
               interface but a DOWN loopback (no socket can leave), mapped to the API's own uid with no capability in
               the parent namespace. The process that called unshare (the "launcher") only waits and passes the exit
               status on; PR_SET_PDEATHSIG kills the worker if the launcher dies.
  filesystem   a new root (pivot_root; the old root is detached): an empty tmpfs with, READ-ONLY, the Python runtime
               (standard library, site-packages) and the twin's own source tree — nothing else of the host: no home
               directory, no key, no environment file, no /proc, no /run (so no Docker socket) — plus /work, a tmpfs of
               the output limit: the ONLY writable place, kernel-capped, invisible outside the namespace. The product
               leaves it through the pipe (ipc.py), counted by the parent.
  privileges   PR_SET_NO_NEW_PRIVS; every capability dropped from the bounding, ambient, permitted, effective and
               inheritable sets; RLIMIT_NPROC 0 (no fork, no thread).
  seccomp      a deny-list filter (BPF through prctl, standard library only — no dependency): sockets, process
               creation and exec, signals to other processes, ptrace, mounts / namespaces, identity changes, links,
               kernel-module / key / bpf / perf interfaces answer EPERM. The architecture is DETECTED explicitly
               (`architecture()`: machine, pointer width, the kernel's seccomp ABI); the filter exists for x86-64 only
               (the system-call numbers are per architecture). Elsewhere `seccomp` is "unsupported_architecture".
  verification (hardening 2026-12-23) the filter is then VERIFIED BY ITS EFFECT, whoever installed it: a set of denied
               system calls is made with arguments an UNFILTERED kernel answers with EBADF / EFAULT / EINVAL / ESRCH
               (or, for a personality query, success) — never EPERM. Only when every one answers EPERM is
               `seccomp_verified` true. A filter that merely exists (seccomp mode 2 — e.g. one a container runtime or
               a sandbox inherited to the process) proves nothing and is not accepted. `complete` requires
               `seccomp is True` AND `seccomp_verified`: on an unsupported architecture the worker is INCOMPLETE and
               the `required` mode refuses — an alternative that is only documented (a unit's SystemCallFilter) is
               never counted as present.

`TWIN_BIM_SANDBOX` = required | preferred (default: required when TWIN_ENV=production, else preferred):

  required   the API refuses to START when the sandbox cannot be established in full (`selftest`), and a worker whose
             report is not complete is killed before it is given the file.
  preferred  whatever the kernel allows is applied (the rlimits, no-new-privs, the capability drop, RLIMIT_NPROC and
             seccomp never need a namespace), what it refuses is logged once and named in every product's pipeline
             record ("sandbox").

`probe()` reports what the calling process can actually reach — it is run INSIDE a worker by the tests (hook action
"probe") and by `python -m PE.twin.bim sandbox-probe`; the measured results are recorded in twin/bim/SECURITY.md.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import errno
import os
import platform
import resource
import signal
import struct
import sys
import sysconfig

ENV_SANDBOX = "TWIN_BIM_SANDBOX"
MODES = ("required", "preferred")
NOFILE = 64
NICE = 10
STDERR_MAX_BYTES = 1024 * 1024
SCRATCH_SLACK_BYTES = 4 * 1024 * 1024       # the scratch tmpfs: the output limit + this (temporary names, directories)

CLONE_NEWNS, CLONE_NEWUTS, CLONE_NEWIPC = 0x00020000, 0x04000000, 0x08000000
CLONE_NEWUSER, CLONE_NEWPID, CLONE_NEWNET = 0x10000000, 0x20000000, 0x40000000
MS_RDONLY, MS_NOSUID, MS_NODEV, MS_NOEXEC, MS_REMOUNT, MS_BIND, MS_REC, MS_PRIVATE = 1, 2, 4, 8, 32, 4096, 16384, 1 << 18
MNT_DETACH = 2
PR_SET_PDEATHSIG, PR_SET_SECCOMP, PR_CAPBSET_DROP, PR_SET_NO_NEW_PRIVS, PR_CAP_AMBIENT = 1, 22, 24, 38, 47
PR_CAP_AMBIENT_CLEAR_ALL = 4
SECCOMP_MODE_FILTER = 2
SECCOMP_RET_KILL_PROCESS, SECCOMP_RET_ERRNO, SECCOMP_RET_ALLOW = 0x80000000, 0x00050000, 0x7FFF0000
AUDIT_ARCH_X86_64 = 0xC000003E
PR_GET_SECCOMP, PR_CAPBSET_READ, PR_GET_NO_NEW_PRIVS, PR_CAP_AMBIENT_IS_SET = 21, 23, 39, 1
SECCOMP_UNSUPPORTED = "unsupported_architecture"
_SYS_PIVOT_ROOT = {"x86_64": 155, "aarch64": 41}
_SYS_CAPSET = {"x86_64": 126, "aarch64": 91}
_SYS_CAPGET = {"x86_64": 125, "aarch64": 90}
EXIT_CPU = 152                               # 128 + SIGXCPU: the worker used its processor-time limit

# x86-64 system calls the worker never needs (it reads a pipe, computes, writes files in /work, writes a pipe)
DENIED_X86_64 = {
    # sockets
    "socket": 41, "connect": 42, "accept": 43, "sendto": 44, "recvfrom": 45, "sendmsg": 46, "recvmsg": 47,
    "shutdown": 48, "bind": 49, "listen": 50, "getsockname": 51, "getpeername": 52, "socketpair": 53,
    "setsockopt": 54, "getsockopt": 55, "accept4": 288, "recvmmsg": 299, "sendmmsg": 307,
    # new processes / programs
    "clone": 56, "fork": 57, "vfork": 58, "execve": 59, "execveat": 322, "clone3": 435,
    # other processes
    "kill": 62, "tkill": 200, "rt_sigqueueinfo": 129, "rt_tgsigqueueinfo": 297, "ptrace": 101,
    "process_vm_readv": 310, "process_vm_writev": 311, "kcmp": 312, "pidfd_send_signal": 424, "pidfd_open": 434,
    "pidfd_getfd": 438, "process_madvise": 440, "setpriority": 141,
    # mounts and namespaces
    "mount": 165, "umount2": 166, "pivot_root": 155, "chroot": 161, "unshare": 272, "setns": 308, "open_tree": 428,
    "move_mount": 429, "fsopen": 430, "fsconfig": 431, "fsmount": 432, "fspick": 433, "mount_setattr": 442,
    # identity
    "setuid": 105, "setgid": 106, "setreuid": 113, "setregid": 114, "setgroups": 116, "setresuid": 117,
    "setresgid": 119, "setfsuid": 122, "setfsgid": 123, "capset": 126,
    # links and device nodes (a product has neither)
    "link": 86, "symlink": 88, "mknod": 133, "mknodat": 259, "linkat": 265, "symlinkat": 266,
    "name_to_handle_at": 303, "open_by_handle_at": 304,
    # kernel interfaces
    "personality": 135, "acct": 163, "swapon": 167, "swapoff": 168, "reboot": 169, "sethostname": 170,
    "setdomainname": 171, "iopl": 172, "ioperm": 173, "init_module": 175, "delete_module": 176, "kexec_load": 246,
    "add_key": 248, "request_key": 249, "keyctl": 250, "perf_event_open": 298, "finit_module": 313,
    "kexec_file_load": 320, "bpf": 321, "userfaultfd": 323, "io_uring_setup": 425, "io_uring_enter": 426,
    "io_uring_register": 427,
}


class SandboxError(RuntimeError):
    """The sandbox the configuration requires cannot be established; the API refuses to start (or to run the job)."""


def mode_from_env(env, *, production: bool) -> str:
    raw = (env.get(ENV_SANDBOX) or "").strip().lower()
    if not raw:
        return "required" if production else "preferred"
    if raw not in MODES:
        raise SandboxError(f"{ENV_SANDBOX}={raw!r} is not one of {', '.join(MODES)}")
    return raw


_libc = None


def libc():
    global _libc
    if _libc is None:
        _libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
    return _libc


def _prctl(option: int, a2=0, a3=0, a4=0, a5=0) -> None:
    if libc().prctl(ctypes.c_int(option), ctypes.c_ulong(a2), ctypes.c_ulong(a3), ctypes.c_ulong(a4), ctypes.c_ulong(a5)) != 0:
        e = ctypes.get_errno()
        raise OSError(e, os.strerror(e))


def _mount(source, target, fstype, flags: int, data=None) -> None:
    enc = lambda s: None if s is None else os.fsencode(s)                      # noqa: E731
    if libc().mount(enc(source), enc(target), enc(fstype), ctypes.c_ulong(flags), enc(data)) != 0:
        e = ctypes.get_errno()
        raise OSError(e, f"mount {target}: {os.strerror(e)}")


def runtime_paths(import_root: str) -> list:
    """What the worker may READ: the interpreter's standard library and extension modules, the site-packages of its
    environment, and the twin package — existing paths only, parents before children."""
    paths = sysconfig.get_paths()
    want = {paths.get("stdlib"), paths.get("platstdlib"), paths.get("purelib"), paths.get("platlib"),
            os.path.join(import_root, "PE", "twin")}
    for p in sys.path:
        if p and os.path.isdir(p) and os.path.realpath(p) != os.path.realpath(import_root) and \
                os.path.realpath(p) != os.path.realpath(os.getcwd()):
            want.add(p)
    real = sorted({os.path.realpath(p) for p in want if p and os.path.exists(p)})
    return [p for p in real if not any(p != q and p.startswith(q.rstrip("/") + "/") for q in real)]


def _readonly_bind(src: str, newroot: str) -> None:
    target = newroot + src
    if os.path.isdir(src):
        os.makedirs(target, exist_ok=True)
    else:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        open(target, "ab").close()
    try:
        _mount(src, target, None, MS_BIND)
    except OSError:
        _mount(src, target, None, MS_BIND | MS_REC)
    keep = os.statvfs(target).f_flag & (MS_NOSUID | MS_NODEV | MS_NOEXEC | 1024 | 2048)        # locked flags stay
    if os.statvfs(target).f_flag & 4096:                                                         # ST_RELATIME
        keep |= 1 << 21
    _mount(None, target, None, MS_REMOUNT | MS_BIND | MS_RDONLY | MS_NOSUID | MS_NODEV | keep)


def _filesystem_view(newroot: str, readonly: list, scratch_bytes: int) -> None:
    arch = platform.machine()
    if arch not in _SYS_PIVOT_ROOT:
        raise OSError(errno.ENOSYS, f"pivot_root: no system call number for {arch}")
    _mount(None, "/", None, MS_REC | MS_PRIVATE)
    _mount("tmpfs", newroot, "tmpfs", MS_NOSUID | MS_NODEV, "size=256k,nr_inodes=4096,mode=755")
    for src in readonly:
        _readonly_bind(src, newroot)
    os.mkdir(newroot + "/work", 0o700)
    _mount("tmpfs", newroot + "/work", "tmpfs", MS_NOSUID | MS_NODEV | MS_NOEXEC,
           f"size={scratch_bytes},nr_inodes=1024,mode=700")
    os.mkdir(newroot + "/.old", 0o700)
    if libc().syscall(ctypes.c_long(_SYS_PIVOT_ROOT[arch]), os.fsencode(newroot), os.fsencode(newroot + "/.old")) != 0:
        e = ctypes.get_errno()
        raise OSError(e, f"pivot_root: {os.strerror(e)}")
    os.chdir("/")
    if libc().umount2(b"/.old", ctypes.c_int(MNT_DETACH)) != 0:
        e = ctypes.get_errno()
        raise OSError(e, f"umount2: {os.strerror(e)}")
    os.rmdir("/.old")
    _mount(None, "/", None, MS_REMOUNT | MS_BIND | MS_RDONLY | MS_NOSUID | MS_NODEV)
    os.chdir("/work")


def _drop_capabilities() -> None:
    try:
        _prctl(PR_CAP_AMBIENT, PR_CAP_AMBIENT_CLEAR_ALL)
    except OSError:
        pass
    for cap in range(64):
        try:
            _prctl(PR_CAPBSET_DROP, cap)
        except OSError as exc:
            if exc.errno == errno.EINVAL:           # past the last capability of this kernel
                break
            if exc.errno != errno.EPERM:            # EPERM: no CAP_SETPCAP — the sets below are still emptied
                raise
    arch = platform.machine()
    header = struct.pack("=Ii", 0x20080522, 0)       # _LINUX_CAPABILITY_VERSION_3, this process
    data = struct.pack("=6I", 0, 0, 0, 0, 0, 0)
    if arch not in _SYS_CAPSET:
        raise OSError(errno.ENOSYS, f"capset: no system call number for {arch}")
    if libc().syscall(ctypes.c_long(_SYS_CAPSET[arch]), header, data) != 0:
        e = ctypes.get_errno()
        raise OSError(e, f"capset: {os.strerror(e)}")
    left = capabilities()
    if left["CapEff"] or left["CapPrm"] or left["CapInh"] or left["CapAmb"]:
        raise OSError(errno.EPERM, "capabilities remain after the drop")


def capabilities() -> dict:
    """The capability sets of this process, asked of the kernel (capget / prctl — there is no /proc in the worker's
    view). CapBnd / CapAmb: bit masks built from PR_CAPBSET_READ / PR_CAP_AMBIENT_IS_SET."""
    arch = platform.machine()
    out = {"CapInh": None, "CapPrm": None, "CapEff": None, "CapBnd": 0, "CapAmb": 0}
    if arch in _SYS_CAPGET:
        header = ctypes.create_string_buffer(struct.pack("=Ii", 0x20080522, 0))
        data = ctypes.create_string_buffer(24)
        if libc().syscall(ctypes.c_long(_SYS_CAPGET[arch]), header, data) == 0:
            e0, p0, i0, e1, p1, i1 = struct.unpack("=6I", data.raw)
            out.update(CapEff=e0 | (e1 << 32), CapPrm=p0 | (p1 << 32), CapInh=i0 | (i1 << 32))
    for cap in range(64):
        r = libc().prctl(ctypes.c_int(PR_CAPBSET_READ), ctypes.c_ulong(cap), ctypes.c_ulong(0), ctypes.c_ulong(0), ctypes.c_ulong(0))
        if r < 0:
            break
        if r == 1:
            out["CapBnd"] |= 1 << cap
        if libc().prctl(ctypes.c_int(PR_CAP_AMBIENT), ctypes.c_ulong(PR_CAP_AMBIENT_IS_SET), ctypes.c_ulong(cap), ctypes.c_ulong(0),
                        ctypes.c_ulong(0)) == 1:
            out["CapAmb"] |= 1 << cap
    return out


def process_state() -> dict:
    """NoNewPrivs and the seccomp mode of this process, asked of the kernel (prctl)."""
    def get(option):
        r = libc().prctl(ctypes.c_int(option), ctypes.c_ulong(0), ctypes.c_ulong(0), ctypes.c_ulong(0), ctypes.c_ulong(0))
        return r if r >= 0 else None
    return {"NoNewPrivs": get(PR_GET_NO_NEW_PRIVS), "Seccomp": get(PR_GET_SECCOMP), **capabilities()}


# The architectures this worker supports, explicitly: the kernel ABI of seccomp(2), the audit architecture its filter
# checks, the denied system calls and the probes that VERIFY them. A machine not listed here is unsupported.
_ARCHITECTURES = {
    "x86_64": {"pointer_bits": 64, "audit_arch": AUDIT_ARCH_X86_64, "seccomp_nr": 317},
}

# (name, number, arguments): denied by the filter; with THESE arguments an unfiltered kernel never answers EPERM for an
# unprivileged process (each is harmless: nothing is created, opened, executed or signalled).
_FILTER_PROBES = {
    "x86_64": (
        ("socket", 41, (-1, -1, -1)),                   # EAFNOSUPPORT / EINVAL
        ("socketpair", 53, (-1, -1, -1, 0)),            # EAFNOSUPPORT
        ("connect", 42, (-1, 0, 0)),                    # EBADF
        ("execve", 59, (0, 0, 0)),                      # EFAULT
        ("ptrace", 101, (-1, 0, 0, 0)),                 # ESRCH / EIO
        ("kill", 62, (0x3FFFFFFF, 0)),                  # ESRCH (signal 0: an existence check only)
        ("keyctl", 250, (-1, 0, 0, 0, 0)),              # EOPNOTSUPP / EINVAL
        ("unshare", 272, (1,)),                         # EINVAL (not a namespace flag)
        ("symlink", 88, (0, 0)),                        # EFAULT
        ("mknod", 133, (0, 0, 0)),                      # EFAULT
        ("personality", 135, (0xFFFFFFFF,)),            # success: a query of the current persona
        ("setuid", 105, (0xFFFFFFFF,)),                 # EINVAL
        ("clone3", 435, (0, 0)),                        # EINVAL
    ),
}


def architecture(deny=()) -> dict:
    """What this process runs on, explicitly: the machine, the pointer width of the interpreter, and whether the
    worker's filter and its verification exist for it. ``deny`` (test only): "architecture" simulates an unsupported
    machine."""
    machine = platform.machine() or "unknown"
    bits = struct.calcsize("P") * 8
    if "architecture" in set(deny or ()):
        machine = "simulated-unsupported"
    spec = _ARCHITECTURES.get(machine)
    supported = spec is not None and spec["pointer_bits"] == bits
    return {"name": f"{machine}/{bits}"[:40], "machine": machine, "pointer_bits": bits, "supported": supported,
            "spec": spec if supported else None}


def verify_filter(arch: dict) -> tuple:
    """-> (verified, problems). Makes each denied probe call; verified only when EVERY one answers EPERM. An
    unsupported architecture has no probes: never verified."""
    probes = _FILTER_PROBES.get(arch.get("machine")) if arch.get("supported") else None
    if not probes:
        return False, [f"no verified system-call filter for {arch.get('name')}"]
    problems = []
    for name, nr, args in probes:
        ctypes.set_errno(0)
        r = libc().syscall(ctypes.c_long(nr), *(ctypes.c_long(a) for a in args))
        err = ctypes.get_errno()
        if not (r == -1 and err == errno.EPERM):
            problems.append(f"{name} not denied ({'ok' if r != -1 else errno.errorcode.get(err, err)})")
    return not problems, problems


def _seccomp(arch: dict | None = None):
    arch = arch or architecture()
    if not arch["supported"]:
        return SECCOMP_UNSUPPORTED
    ins = [struct.pack("=HBBI", 0x20, 0, 0, 4),                               # A = seccomp_data.arch
           struct.pack("=HBBI", 0x15, 1, 0, AUDIT_ARCH_X86_64),               # x86-64? skip the kill
           struct.pack("=HBBI", 0x06, 0, 0, SECCOMP_RET_KILL_PROCESS),
           struct.pack("=HBBI", 0x20, 0, 0, 0),                               # A = seccomp_data.nr
           struct.pack("=HBBI", 0x35, 0, 1, 0x40000000),                      # the x32 ABI: refused
           struct.pack("=HBBI", 0x06, 0, 0, SECCOMP_RET_ERRNO | errno.EPERM)]
    for nr in sorted(set(DENIED_X86_64.values())):
        ins.append(struct.pack("=HBBI", 0x15, 0, 1, nr))
        ins.append(struct.pack("=HBBI", 0x06, 0, 0, SECCOMP_RET_ERRNO | errno.EPERM))
    ins.append(struct.pack("=HBBI", 0x06, 0, 0, SECCOMP_RET_ALLOW))
    blob = ctypes.create_string_buffer(b"".join(ins))

    class Prog(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]
    prog = Prog(len(ins), ctypes.cast(blob, ctypes.c_void_p))
    # seccomp(SECCOMP_SET_MODE_FILTER, SECCOMP_FILTER_FLAG_TSYNC): every thread of the process, not only this one
    if libc().syscall(ctypes.c_long(arch["spec"]["seccomp_nr"]), ctypes.c_uint(1), ctypes.c_uint(1), ctypes.byref(prog)) != 0:
        e = ctypes.get_errno()
        raise OSError(e, f"seccomp: {os.strerror(e)}")
    return True


def _rlimit(which: int, value: int) -> None:
    soft, hard = resource.getrlimit(which)
    cap = value if hard == resource.RLIM_INFINITY else min(value, hard)
    resource.setrlimit(which, (cap, cap))


def enter(cfg: dict, keep_fds: tuple = (), preload=None) -> dict:
    """`begin` + `finish` in one call (a process that has imported nothing that starts threads)."""
    return finish(cfg, begin(cfg, keep_fds), preload)


def begin(cfg: dict, keep_fds: tuple = ()) -> dict:
    """Phase 1 — in a process that is still SINGLE-THREADED (the worker's boot line loads this file on its own, before
    the twin package: a user namespace cannot be created by a process with threads, and an import may start some):
    the rlimits, the namespaces and the one fork. Returns the report in the process that is to do the work; the
    launcher never returns from here. cfg: mode, newroot (an empty directory), scratch_bytes, cpu_s, fsize_bytes, deny
    (test only: features the kernel is to 'refuse')."""
    mode, deny = cfg["mode"], set(cfg.get("deny") or ())
    report = {"mode": mode, "user_namespace": False, "network_namespace": False, "pid_namespace": False,
              "mount_namespace": False, "filesystem_view": False, "no_new_privs": False, "capabilities_dropped": False,
              "seccomp": False, "seccomp_verified": False, "architecture": architecture(deny)["name"],
              "rlimits": False, "complete": False, "missing": []}

    def missing(what: str, exc: BaseException | None = None) -> None:
        report["missing"].append(what if exc is None else f"{what}: {type(exc).__name__} {getattr(exc, 'errno', '')}".strip())

    # 1. limits that need no privilege
    try:
        _rlimit(resource.RLIMIT_CORE, 0)
        _rlimit(resource.RLIMIT_NOFILE, NOFILE)
        cpu = int(cfg["cpu_s"])
        soft, hard = resource.getrlimit(resource.RLIMIT_CPU)
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 2 if hard == resource.RLIM_INFINITY else min(cpu + 2, hard)))
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        _rlimit(resource.RLIMIT_FSIZE, int(cfg["fsize_bytes"]))
        try:
            os.nice(NICE)
        except OSError:
            pass
        report["rlimits"] = True
    except (OSError, ValueError) as exc:
        missing("rlimits", exc)

    # 2. namespaces + one fork (the worker proper becomes process 1 of the PID namespace)
    uid, gid = os.geteuid(), os.getegid()
    namespaces = False
    try:
        if "namespaces" in deny:
            raise PermissionError(errno.EPERM, "refused (test)")
        # a user namespace cannot be left again: try it in a throwaway child first, so that a kernel (or an AppArmor /
        # container policy) that refuses any part of it leaves THIS process as it was — the degraded mode, not a crash
        trial = os.fork()
        if trial == 0:
            try:
                _unshare_and_map(uid, gid)
                os._exit(0)
            except BaseException as exc:                                  # noqa: BLE001 — reported through the status
                os._exit(getattr(exc, "errno", None) or 1)
        _, status = os.waitpid(trial, 0)
        if not os.WIFEXITED(status) or os.WEXITSTATUS(status) != 0:
            code = os.WEXITSTATUS(status) if os.WIFEXITED(status) else errno.EPERM
            raise OSError(code, os.strerror(code))
        _unshare_and_map(uid, gid)
        namespaces = True
    except (OSError, AttributeError) as exc:
        missing("namespaces (user, pid, network, mount)", exc)
    if namespaces:
        pid = os.fork()
        if pid:
            _launcher_wait(pid, keep_fds)                       # never returns
        _prctl(PR_SET_PDEATHSIG, int(signal.SIGKILL))
        # process 1 of a PID namespace ignores a signal whose action is the default — also the kernel's SIGXCPU at the
        # soft processor-time limit. A handler makes it count (the hard limit, 2 s later, is a SIGKILL regardless).
        signal.signal(signal.SIGXCPU, lambda *_: os._exit(EXIT_CPU))
        report.update(user_namespace=True, network_namespace=True, pid_namespace=os.getpid() == 1)
        if os.getpid() != 1:
            missing("pid namespace")
    return report


def finish(cfg: dict, report: dict, preload=None) -> dict:
    """Phase 2 — in the worker proper: `preload()` (everything the stages will import, loaded BEFORE the filesystem view
    is entered), then the view (cfg: newroot, readonly, scratch_bytes), the privilege drop, RLIMIT_NPROC and seccomp."""
    deny = set(cfg.get("deny") or ())

    def missing(what: str, exc: BaseException | None = None) -> None:
        report["missing"].append(what if exc is None else f"{what}: {type(exc).__name__} {getattr(exc, 'errno', '')}".strip())

    if preload is not None:
        preload()
    # capabilities, no-new-privs and RLIMIT_NPROC are per THREAD: the worker must be one (the boot line keeps the one
    # thread-starting import of the twin package — duckdb — out of it; BLAS is pinned to one thread by the environment)
    try:
        threads = len(os.listdir("/proc/self/task"))
    except OSError:
        threads = 1
    if threads != 1:
        report["rlimits"] = False
        missing(f"single thread ({threads} threads after the imports)")
    if report.get("user_namespace"):
        # 3. the filesystem view
        try:
            if "filesystem" in deny:
                raise PermissionError(errno.EPERM, "refused (test)")
            _filesystem_view(cfg["newroot"], list(cfg["readonly"]), int(cfg["scratch_bytes"]))
            report.update(mount_namespace=True, filesystem_view=True)
        except OSError as exc:
            report["mount_namespace"] = True
            missing("filesystem view", exc)


    # 4. privileges
    try:
        _prctl(PR_SET_NO_NEW_PRIVS, 1)
        report["no_new_privs"] = True
    except OSError as exc:
        missing("no_new_privs", exc)
    try:
        _drop_capabilities()
        report["capabilities_dropped"] = True
    except OSError as exc:
        missing("capability drop", exc)
    try:
        resource.setrlimit(resource.RLIMIT_NPROC, (0, 0))
    except (OSError, ValueError) as exc:
        report["rlimits"] = False
        missing("RLIMIT_NPROC", exc)
    # 5. seccomp — installed (supported architectures), then VERIFIED by its effect, whoever installed it
    arch = architecture(deny)
    try:
        if "seccomp" in deny:
            raise PermissionError(errno.EPERM, "refused (test)")
        report["seccomp"] = _seccomp(arch)
        if report["seccomp"] == SECCOMP_UNSUPPORTED:
            missing(f"seccomp: no filter for {arch['name']} (supported: {', '.join(sorted(_ARCHITECTURES))})")
    except OSError as exc:
        missing("seccomp", exc)
    verified, problems = verify_filter(arch)
    report["seccomp_verified"] = verified
    if not verified:
        missing("seccomp not effective: " + "; ".join(problems[:4]))
    report["complete"] = is_complete(report)
    return report


def _unshare_and_map(uid: int, gid: int) -> None:
    os.unshare(CLONE_NEWUSER | CLONE_NEWPID | CLONE_NEWNET | CLONE_NEWNS | CLONE_NEWIPC | CLONE_NEWUTS)
    try:
        with open("/proc/self/setgroups", "w") as fh:
            fh.write("deny")
    except OSError:
        pass
    with open("/proc/self/uid_map", "w") as fh:
        fh.write(f"{uid} {uid} 1\n")
    with open("/proc/self/gid_map", "w") as fh:
        fh.write(f"{gid} {gid} 1\n")


def is_complete(report: dict) -> bool:
    """Every layer established AND the system-call filter VERIFIED BY ITS EFFECT (``seccomp_verified``) — whoever
    installed it. "unsupported_architecture" is NOT complete (hardening 2026-12-23: it used to be), and neither is a
    filter that is merely present: a required layer that is missing is never reported as present. (A deployment
    unit's SystemCallFilter cannot be the worker's filter: the API it confines must fork, exec, unshare, mount and
    kill to run workers, so those calls stay open in the worker — the verification sees it. twin/bim/SECURITY.md.)"""
    return all(report.get(k) is True for k in ("user_namespace", "network_namespace", "pid_namespace", "mount_namespace",
                                               "filesystem_view", "no_new_privs", "capabilities_dropped", "rlimits",
                                               "seccomp_verified"))


def _launcher_wait(pid: int, keep_fds: tuple) -> None:
    """The process that created the namespaces: hold nothing, wait for the worker, pass its fate on."""
    for fd in keep_fds:
        try:
            os.close(fd)
        except OSError:
            pass
    cpu_limit = resource.getrlimit(resource.RLIMIT_CPU)[0]
    while True:
        try:
            _, status, usage = os.wait4(pid, 0)
            break
        except InterruptedError:
            continue
        except ChildProcessError:
            os._exit(70)
    if os.WIFSIGNALED(status):
        sig = os.WTERMSIG(status)
        if sig == signal.SIGKILL and cpu_limit != resource.RLIM_INFINITY and usage.ru_utime + usage.ru_stime >= cpu_limit:
            os._exit(EXIT_CPU)                          # killed by the kernel at the hard processor-time limit
        try:
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
            signal.signal(sig, signal.SIG_DFL)
            os.kill(os.getpid(), sig)
        except (OSError, ValueError):
            pass
        os._exit(128 + sig)
    os._exit(os.WEXITSTATUS(status))


# ---- the probe: what can this process actually reach? -------------------------------------------------------------
def probe(spec: dict | None = None) -> dict:
    """Facts about the calling process's reach. spec: {"read": [paths], "write": [dirs], "connect": [[host, port]],
    "signal": pid}. Nothing is changed outside a file it creates and removes in each `write` directory; the signal
    probe sends signal 0 (existence / permission check only)."""
    spec = spec or {}
    out: dict = {"pid": os.getpid(), "ppid": os.getppid(), "uid": os.getuid(), "euid": os.geteuid(), "gid": os.getgid(),
                 "groups": sorted(os.getgroups())[:32]}
    try:
        out["kernel"] = process_state()                    # NoNewPrivs, Seccomp, capability sets — prctl / capget
    except OSError as exc:
        out["kernel"] = f"unavailable ({type(exc).__name__})"
    status = {}
    try:
        with open("/proc/self/status") as fh:
            for line in fh:
                k, _, v = line.partition(":")
                if k in ("NoNewPrivs", "Seccomp", "Seccomp_filters", "CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb", "NSpid",
                         "Uid", "Gid"):
                    status[k] = " ".join(v.split())
        out["proc_status"] = status
    except OSError as exc:
        out["proc_status"] = f"unreadable ({errno.errorcode.get(exc.errno, exc.errno)})"
    try:
        out["visible_processes"] = sum(1 for d in os.listdir("/proc") if d.isdigit())
    except OSError:
        out["visible_processes"] = 0
    ns = {}
    for name in ("user", "pid", "net", "mnt", "ipc", "uts"):
        try:
            ns[name] = os.readlink(f"/proc/self/ns/{name}")
        except OSError:
            ns[name] = None
    out["namespaces"] = ns
    try:
        out["root_entries"] = sorted(os.listdir("/"))[:64]
    except OSError as exc:
        out["root_entries"] = f"unreadable ({type(exc).__name__})"
    readable = {}
    home = os.path.expanduser("~")
    for p in ["/etc/passwd", "/etc/shadow", os.path.join(home, ".ssh"), os.path.join(home, ".pgpass"), "/var/run/docker.sock",
              "/run/docker.sock", f"/proc/{os.getppid()}/environ", "/proc/1/environ", *list(spec.get("read") or [])]:
        try:
            if os.path.isdir(p):
                os.listdir(p)
                readable[p] = "listable"
            elif os.path.exists(p):
                with open(p, "rb") as fh:
                    fh.read(1)
                readable[p] = "readable"
            else:
                readable[p] = "absent"
        except OSError as exc:
            readable[p] = f"refused ({errno.errorcode.get(exc.errno, exc.errno)})"
    out["read"] = readable
    writable = {}
    for d in ["/tmp", home, os.getcwd(), "/", *list(spec.get("write") or [])]:
        name = os.path.join(d, f".pe-bim-probe-{os.getpid()}")
        try:
            with open(name, "wb") as fh:
                fh.write(b"x")
            os.unlink(name)
            writable[d] = "writable"
        except OSError as exc:
            writable[d] = f"refused ({errno.errorcode.get(exc.errno, exc.errno)})"
    out["write"] = writable
    net: dict = {}
    try:
        import socket
        try:
            net["interfaces"] = [n for _, n in socket.if_nameindex()]
        except OSError as exc:
            net["interfaces"] = f"refused ({errno.errorcode.get(exc.errno, exc.errno)})"
        for host, port in [("127.0.0.1", 9), *[tuple(x) for x in (spec.get("connect") or [])]]:
            key = f"{host}:{port}"
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            except OSError as exc:
                net[key] = f"no socket ({errno.errorcode.get(exc.errno, exc.errno)})"
                continue
            try:
                s.settimeout(1.0)
                s.connect((host, int(port)))
                net[key] = "connected"
            except OSError as exc:
                net[key] = f"refused ({errno.errorcode.get(exc.errno, exc.errno) if exc.errno else type(exc).__name__})"
            finally:
                s.close()
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                s.connect("/var/run/docker.sock")
                net["docker_socket"] = "connected"
            except OSError as exc:
                net["docker_socket"] = f"refused ({errno.errorcode.get(exc.errno, exc.errno)})"
            finally:
                s.close()
        except OSError as exc:
            net["docker_socket"] = f"no socket ({errno.errorcode.get(exc.errno, exc.errno)})"
    except ImportError as exc:
        net["socket_module"] = f"not importable ({exc.name})"
    out["network"] = net
    acts = {}
    try:
        pid = os.fork()
        if pid == 0:
            os._exit(0)
        os.waitpid(pid, 0)
        acts["fork"] = "allowed"
    except OSError as exc:
        acts["fork"] = f"refused ({errno.errorcode.get(exc.errno, exc.errno)})"
    try:
        import threading
        t = threading.Thread(target=lambda: None)
        t.start()
        t.join()
        acts["thread"] = "allowed"
    except (RuntimeError, OSError) as exc:
        acts["thread"] = f"refused ({type(exc).__name__})"
    try:
        pid = os.posix_spawn("/bin/true", ["/bin/true"], {})
        os.waitpid(pid, 0)
        acts["exec"] = "allowed"
    except OSError as exc:
        acts["exec"] = f"refused ({errno.errorcode.get(exc.errno, exc.errno)})"
    target = spec.get("signal")
    if isinstance(target, int) and target > 1:
        try:
            os.kill(target, 0)
            acts["signal_api_process"] = "allowed"
        except OSError as exc:
            acts["signal_api_process"] = f"refused ({errno.errorcode.get(exc.errno, exc.errno)})"
    try:
        os.symlink("/etc/passwd", f".pe-bim-probe-link-{os.getpid()}")
        os.unlink(f".pe-bim-probe-link-{os.getpid()}")
        acts["symlink"] = "allowed"
    except OSError as exc:
        acts["symlink"] = f"refused ({errno.errorcode.get(exc.errno, exc.errno)})"
    out["actions"] = acts
    out["rlimits"] = {n: list(resource.getrlimit(getattr(resource, "RLIMIT_" + n)))
                      for n in ("AS", "CPU", "FSIZE", "NOFILE", "NPROC", "CORE")}
    out["environment_keys"] = sorted(os.environ)
    return out
