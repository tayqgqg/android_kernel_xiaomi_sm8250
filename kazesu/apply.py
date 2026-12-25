#!/usr/bin/env python3
"""Add CONFIG_KSU_SUSFS to a KazeSU checkout. Usage: apply.py <KazeSU/kernel>"""
import os, re, shutil, sys

root = sys.argv[1]
here = os.path.dirname(os.path.abspath(__file__))

def sub(path, old, new, count=1):
    p = os.path.join(root, path)
    s = open(p).read()
    if old not in s:
        sys.exit(f"apply.py: anchor not found in {path}: {old!r}")
    open(p, "w").write(s.replace(old, new, count))

if "config KSU_SUSFS\n" in open(os.path.join(root, "Kconfig")).read():
    sys.exit(0)

shutil.copy(os.path.join(here, "susfs_bridge.c"), os.path.join(root, "feature/susfs_bridge.c"))
sub("Kbuild", "obj-$(CONFIG_KSU) += kernelsu.o",
    "kernelsu-$(CONFIG_KSU_SUSFS) += feature/susfs_bridge.o\n\nobj-$(CONFIG_KSU) += kernelsu.o")

# Kconfig menu, placed before the last endmenu.
p = os.path.join(root, "Kconfig")
s = open(p).read()
i = s.rindex("endmenu")
open(p, "w").write(s[:i] + open(os.path.join(here, "Kconfig.susfs")).read() + "\n" + s[i:])

for n in ("SETUID", "INITRC", "INPUT"):
    sub("Kconfig", f"config KSU_MANUAL_HOOK_AUTO_{n}_HOOK\n", f"config KSU_MANUAL_HOOK_AUTO_{n}_HOOK\n\tdepends on !KSU_SUSFS\n")

# The tree already carries the SUSFS call sites; skip checks for other hooks.
for f in ("newfstat_ret", "fstat64_ret"):
    p = os.path.join(root, "tools/manual_hook_check.mk")
    s = open(p).read()
    s = re.sub(rf"(\$\(eval \$\(call check_ksu_hook,ksu_handle_{f},.*\n)", r"ifndef CONFIG_KSU_SUSFS\n\1endif\n", s)
    open(p, "w").write(s)

# su_compat must be a static key: fs/exec.c, open.c and stat.c test it directly.
sub("feature/sucompat.h", "extern bool ksu_su_compat_enabled;", """#ifdef CONFIG_KSU_SUSFS
#include <linux/jump_label.h>
extern struct static_key_true ksu_su_compat_enabled;
#else
extern bool ksu_su_compat_enabled;
#endif""")
sub("feature/sucompat.h", "int ksu_handle_faccessat(int *dfd, const char __user **filename_user, int *mode, int *__unused_flags);\nint ksu_handle_stat(int *dfd, const char __user **filename_user, int *flags);",
    """#ifdef CONFIG_KSU_SUSFS
int ksu_handle_faccessat(int *dfd, struct filename **filename, int *mode, int *flags);
int ksu_handle_stat(int *dfd, struct filename **filename, int *flags);
#else
int ksu_handle_faccessat(int *dfd, const char __user **filename_user, int *mode, int *__unused_flags);
int ksu_handle_stat(int *dfd, const char __user **filename_user, int *flags);
#endif""")
p = os.path.join(root, "feature/sucompat.c")
s = open(p).read()
s = s.replace("bool ksu_su_compat_enabled __read_mostly = true;", """#ifdef CONFIG_KSU_SUSFS
DEFINE_STATIC_KEY_TRUE(ksu_su_compat_enabled);
#define ksu_su_compat_on() static_key_enabled(&ksu_su_compat_enabled)
#else
bool ksu_su_compat_enabled __read_mostly = true;
#define ksu_su_compat_on() ksu_su_compat_enabled
#endif""")
s = s.replace("ksu_su_compat_enabled ? 1 : 0", "ksu_su_compat_on() ? 1 : 0")
s = s.replace("!ksu_su_compat_enabled", "!ksu_su_compat_on()")
s = s.replace("    ksu_su_compat_enabled = enable;\n", """#ifdef CONFIG_KSU_SUSFS
    if (enable)
        static_branch_enable(&ksu_su_compat_enabled);
    else
        static_branch_disable(&ksu_su_compat_enabled);
#else
    ksu_su_compat_enabled = enable;
#endif
""")
# User-pointer variants give way to the struct filename ones in the bridge.
for name in ("faccessat", "stat"):
    m = re.search(rf"^int ksu_handle_{name}\(.*?^}}\n", s, re.M | re.S)
    if not m:
        sys.exit("apply.py: handler not found: " + name)
    s = s[:m.start()] + "#ifndef CONFIG_KSU_SUSFS\n" + m.group(0) + "#endif\n" + s[m.end():]
open(p, "w").write(s)

# setresuid(ruid, euid, suid) is called before the credentials change.
sub("hook/setuid_hook.c", "int ksu_handle_setresuid(uid_t old_uid, uid_t new_uid)\n{",
    """#ifdef CONFIG_KSU_SUSFS
#include <linux/susfs_def.h>
static int ksu_do_setuid(uid_t old_uid, uid_t new_uid);

int ksu_handle_setresuid(uid_t ruid, uid_t euid, uid_t suid)
{
    /* Root daemons changing uid are none of our business. */
    if (!is_zygote(current_cred()))
        return 0;
    return ksu_do_setuid(current_uid().val, ruid);
}

static int ksu_do_setuid(uid_t old_uid, uid_t new_uid)
#else
int ksu_handle_setresuid(uid_t old_uid, uid_t new_uid)
#endif
{""")
sub("hook/setuid_hook.c", "    // Handle kernel umount\n", """#ifdef CONFIG_KSU_SUSFS
    if (!ksu_is_allow_uid_for_current(new_uid) && !is_uid_manager(new_uid))
        susfs_set_current_proc_no_su();
#endif

    // Handle kernel umount
""")
sub("hook/setuid_hook.c", '#include "klog.h"', '#include "selinux/selinux.h"\n#include "klog.h"')

# Mark umounted apps for SUSFS, even when KSU itself has nothing to unmount.
sub("feature/kernel_umount.c", "int ksu_handle_umount(uid_t old_uid, uid_t new_uid)\n{",
    """#ifdef CONFIG_KSU_SUSFS
#include <linux/susfs_def.h>
extern struct work_struct susfs_extra_works;
#endif

int ksu_handle_umount(uid_t old_uid, uid_t new_uid)
{
#ifdef CONFIG_KSU_SUSFS
    if ((is_appuid(new_uid) && ksu_uid_should_umount(new_uid)) || is_isolated_process(new_uid)) {
        if (!work_pending(&susfs_extra_works))
            schedule_work(&susfs_extra_works);
        susfs_set_current_proc_umounted();
    }
#endif
""")

# init.rc: fs/read_write.c passes only fd, fs/stat.c passes the size pointer.
sub("runtime/ksud.h", "int ksu_handle_sys_read(unsigned int fd, char __user **buf_ptr, size_t *count_ptr);", """#ifdef CONFIG_KSU_SUSFS
int ksu_handle_sys_read(unsigned int fd);
void ksu_handle_vfs_fstat(int fd, loff_t *kstat_size_ptr);
void ksu_susfs_stop_init_rc_hook(void);
void ksu_susfs_stop_input_hook(void);
#else
int ksu_handle_sys_read(unsigned int fd, char __user **buf_ptr, size_t *count_ptr);
#endif""")
sub("runtime/ksud_integration.c", "int ksu_handle_sys_read(unsigned int fd, char __user **buf_ptr, size_t *count_ptr)\n{", """#ifdef CONFIG_KSU_SUSFS
int ksu_handle_sys_read(unsigned int fd)
#else
int ksu_handle_sys_read(unsigned int fd, char __user **buf_ptr, size_t *count_ptr)
#endif
{""")
sub("runtime/ksud_integration.c", "    /* init.rc is proxied through the patched read path / LSM helper. */\n", """#ifdef CONFIG_KSU_SUSFS
    ksu_susfs_stop_init_rc_hook();
#endif
""")
sub("runtime/ksud_integration.c", "void ksu_stop_input_hook_runtime(void)\n{\n", """void ksu_stop_input_hook_runtime(void)
{
#ifdef CONFIG_KSU_SUSFS
    ksu_susfs_stop_input_hook();
#endif
""")
sub("runtime/ksud_integration.c", "#ifdef CONFIG_KSU_TRACEPOINT_HOOK\nstatic long (*orig_sys_fstat)", """#ifdef CONFIG_KSU_SUSFS
void ksu_handle_vfs_fstat(int fd, loff_t *kstat_size_ptr)
{
    if (ksu_stat_is_init_rc(fd))
        *kstat_size_ptr += ksu_rc_len + module_rc_len;
}
#endif

#ifdef CONFIG_KSU_TRACEPOINT_HOOK
static long (*orig_sys_fstat)""")

# reboot() carries the SUSFS commands.
sub("supercall/supercall.c", "int ksu_handle_sys_reboot(int magic1, int magic2, unsigned int cmd, void __user **arg)\n{\n    int fd;\n", """#ifdef CONFIG_KSU_SUSFS
#include <linux/susfs_def.h>
extern int ksu_handle_susfs_cmd(unsigned int cmd, void __user **arg);
#endif

int ksu_handle_sys_reboot(int magic1, int magic2, unsigned int cmd, void __user **arg)
{
    int fd;

#ifdef CONFIG_KSU_SUSFS
    if (magic1 == KSU_INSTALL_MAGIC1 && magic2 == SUSFS_MAGIC && current_uid().val == 0)
        return ksu_handle_susfs_cmd(cmd, arg);
#endif
""")

sub("core/init.c", "    ksu_feature_init();", """#ifdef CONFIG_KSU_SUSFS
    susfs_init();
#endif

    ksu_feature_init();""")
sub("core/init.c", "#ifdef CONFIG_KSU_MANUAL_HOOK\n", "#ifdef CONFIG_KSU_SUSFS\n#include <linux/susfs.h>\n#endif\n#ifdef CONFIG_KSU_MANUAL_HOOK\n")
sub("runtime/ksud_integration.c", "            setup_ksu_cred();\n", """            setup_ksu_cred();
#ifdef CONFIG_KSU_SUSFS
            {
                extern void ksu_susfs_cache_sid(void);
                ksu_susfs_cache_sid();
                susfs_start_sdcard_monitor_fn();
            }
#endif
""")
sub("runtime/ksud_integration.c", "#include", "#ifdef CONFIG_KSU_SUSFS\n#include <linux/susfs.h>\n#endif\n#include")

# --- Linux 4.19 build fixes -------------------------------------------------
sub("core/init.c", "#else\nMODULE_IMPORT_NS(VFS_", "#elif LINUX_VERSION_CODE >= KERNEL_VERSION(5, 4, 0)\nMODULE_IMPORT_NS(VFS_")
sub("hook/setuid_hook.h", "int ksu_handle_setresuid(uid_t old_uid, uid_t new_uid);", """#ifdef CONFIG_KSU_SUSFS
int ksu_handle_setresuid(uid_t ruid, uid_t euid, uid_t suid);
#else
int ksu_handle_setresuid(uid_t old_uid, uid_t new_uid);
#endif""")
sub("hook/lsm_hooks.c", "#include <linux/security.h>\n", "#include <linux/security.h>\n#include <linux/lsm_hooks.h>\n")
sub("infra/su_mount_ns.c", "#include <uapi/linux/mount.h>", "#include <linux/mount.h>\n#include <linux/fs.h>")
# CPU spoofing needs the 5.10+ vDSO layout.
p = os.path.join(root, "extension/cpu_spoof.c")
lines = open(p).read().split("\n")
guard = "#if defined(CONFIG_ARM64) || defined(__aarch64__)"
idx = [i for i, l in enumerate(lines) if l == guard]
for i in idx:
    lines[i] = "#if (defined(CONFIG_ARM64) || defined(__aarch64__)) && LINUX_VERSION_CODE >= KERNEL_VERSION(5, 10, 0)"
open(p, "w").write("\n".join(lines))

# Before 5.11 there is no seccomp action cache: drop seccomp for root and the manager instead.
p = os.path.join(root, "infra/seccomp_cache.c")
s = open(p).read()
i = s.index("struct action_cache {")
open(p, "w").write(s[:i] + "#ifdef SECCOMP_ARCH_NATIVE_NR\n" + s[i:] + """#else
void ksu_seccomp_clear_cache(struct seccomp_filter *filter, int nr)
{
}

void ksu_seccomp_allow_cache(struct seccomp_filter *filter, int nr)
{
}
#endif
""")
sub("policy/app_profile.c", "static void disable_seccomp(void)", "void ksu_disable_seccomp(void);\nstatic void disable_seccomp(void)")
p = os.path.join(root, "policy/app_profile.c")
open(p, "a").write("""
void ksu_disable_seccomp(void)
{
    disable_seccomp();
}
""")
sub("hook/setuid_hook.c", "        ksu_install_fd();\n        return 0;", """        ksu_install_fd();
#if LINUX_VERSION_CODE < KERNEL_VERSION(5, 11, 0)
        ksu_disable_seccomp();
#endif
        return 0;""")
sub("hook/setuid_hook.c", "    if (ksu_is_allow_uid_for_current(new_uid)) {\n", """    if (ksu_is_allow_uid_for_current(new_uid)) {
#if LINUX_VERSION_CODE < KERNEL_VERSION(5, 11, 0)
        ksu_disable_seccomp();
#endif
""")
sub("hook/setuid_hook.c", '#include "klog.h"', '#include <linux/version.h>\nvoid ksu_disable_seccomp(void);\n#include "klog.h"')

# Take BakaSU's 4.19-aware versions of the policydb functions.
blocks = open(os.path.join(here, "sepolicy_419.c")).read().split("//@@ ")[1:]
p = os.path.join(root, "selinux/sepolicy.c")
for block in blocks:
    name, body = block.split("\n", 1)
    s = open(p).read()
    m = re.search(rf"^static [\w \*]*?\b{name}\([^;{{]*?\)\n\{{\n.*?^\}}\n", s, re.M | re.S)
    if not m:
        sys.exit("apply.py: sepolicy function not found: " + name)
    open(p, "w").write(s[:m.start()] + body.rstrip("\n") + "\n" + s[m.end():])
s = open(p).read()
i = s.rindex("#include")
i = s.index("\n", i) + 1
open(p, "w").write(s[:i] + """#include <linux/version.h>
#include <linux/flex_array.h>
#ifdef CONFIG_KSU_SUSFS
extern int susfs_add_sus_type(const char *secctx, u32 type_value);
#endif
""" + s[i:])

sub("selinux/rules.c", "static struct mutex *ksu_sel_mutex_ptr = NULL;", "static struct mutex *ksu_sel_mutex_ptr __maybe_unused = NULL;")
sub("selinux/rules.c", "static u32 *latest_granting_ptr = NULL;", "static u32 *latest_granting_ptr __maybe_unused = NULL;")
sub("policy/app_profile.c", "    atomic_set(&current->seccomp.filter_count, 0);\n", """#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 9, 0)
    atomic_set(&current->seccomp.filter_count, 0);
#endif
""")
# The 4.19 release helper takes the task and only drops its filter reference.
sub("policy/app_profile.c", "void seccomp_filter_release(struct task_struct *tsk);", """#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 9, 0)
void seccomp_filter_release(struct task_struct *tsk);
#else
#define seccomp_filter_release put_seccomp_filter
#endif""")

# The tracepoint-only user-pointer handler shares its name with the SUSFS one.
for f in ("feature/sucompat.c", "feature/sucompat.h", "hook/syscall_event_bridge.c"):
    p = os.path.join(root, f)
    s = open(p).read()
    s = re.sub(r"ksu_handle_execveat_sucompat\((const char __user|filename_user)", r"ksu_handle_execveat_sucompat_user(\1", s)
    open(p, "w").write(s)

p = os.path.join(root, "infra/file_wrapper.c")
s = open(p).read()
# iopoll appeared in 5.1, remap_file_range in 4.20.
s = s.replace("#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 1, 0)\nstatic int ksu_wrapper_iopoll",
              "#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 1, 0)\n#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 1, 0)\nstatic int ksu_wrapper_iopoll")
s = s.replace("    return orig->f_op->iopoll(kiocb, spin);\n}\n#endif\n", "    return orig->f_op->iopoll(kiocb, spin);\n}\n#endif\n#endif\n")
s = s.replace("    p->ops.iopoll = fp->f_op->iopoll ? ksu_wrapper_iopoll : NULL;\n",
              "#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 1, 0)\n    p->ops.iopoll = fp->f_op->iopoll ? ksu_wrapper_iopoll : NULL;\n#endif\n")
s, n = re.subn(r"(// no REMAP_FILE_DEDUP.*?\n)?(static loff_t ksu_wrapper_remap_file_range\(.*?^\}\n)",
               r"#if LINUX_VERSION_CODE >= KERNEL_VERSION(4, 20, 0)\n\2#endif\n", s, flags=re.M | re.S)
s = s.replace("    p->ops.remap_file_range = fp->f_op->remap_file_range ? ksu_wrapper_remap_file_range : NULL;\n",
              "#if LINUX_VERSION_CODE >= KERNEL_VERSION(4, 20, 0)\n    p->ops.remap_file_range = fp->f_op->remap_file_range ? ksu_wrapper_remap_file_range : NULL;\n#endif\n")
open(p, "w").write(s)

sub("sulog/event.c", "#include <linux/minmax.h>", "#include <linux/kernel.h>")
sub("supercall/dispatch.c", "#include", "#include <linux/sched/signal.h>\n#include <linux/sched/task.h>\n#include <linux/init_task.h>\n#include")

# Syscall-table handlers only exist in tracepoint mode; they break a manual-hook link.
p = os.path.join(root, "feature/sucompat.c")
s = open(p).read()
for pat in (r"long ksu_handle_faccessat_sucompat", r"long ksu_handle_stat_sucompat",
            r"static long ksu_handle_execve_sucompat_common", r"long ksu_handle_execve_sucompat",
            r"long ksu_handle_execveat_sucompat_user"):
    m = re.search(rf"^{pat}\([^;{{]*?\)\n\{{\n.*?^\}}\n", s, re.M | re.S)
    if not m:
        sys.exit("apply.py: tracepoint handler not found: " + pat)
    s = s[:m.start()] + "#ifdef CONFIG_KSU_TRACEPOINT_HOOK\n" + m.group(0) + "#endif\n" + s[m.end():]
open(p, "w").write(s)

# fs/exec.c passes struct user_arg_ptr *, and reads 0 as "this became an su session".
p = os.path.join(root, "feature/sucompat.c")
s = open(p).read()
m = re.search(r"^int ksu_handle_execveat\(int \*fd.*?^\}\n", s, re.M | re.S)
if not m:
    sys.exit("apply.py: ksu_handle_execveat not found")
body = m.group(0)
decl = "    struct user_arg_ptr uargv = { .ptr.native = (const char __user *const __user *)argv };\n"
if decl not in body:
    sys.exit("apply.py: argv declaration changed")
body = body.replace(decl, """#ifdef CONFIG_KSU_SUSFS
    struct user_arg_ptr uargv = *(struct user_arg_ptr *)argv;
    const int not_su = -EINVAL;
#else
    struct user_arg_ptr uargv = { .ptr.native = (const char __user *const __user *)argv };
    const int not_su = 0;
#endif
""")
head, tail = body.split("    escape_with_root_profile();", 1)
head = head.replace("return 0;", "return not_su;")
s = s[:m.start()] + head + "    escape_with_root_profile();" + tail + s[m.end():]
open(p, "w").write(s)

# CPU spoof on arm64 before 5.10: MIDR, BogoMIPS and hwcap only. The kernel
# symbols are referenced directly, so kallsyms (and symbol hiding) is not needed.
p = os.path.join(root, "extension/cpu_spoof.c")
s = open(p).read()
s = s.replace('#include "klog.h" // IWYU pragma: keep\n', '''#include "klog.h" // IWYU pragma: keep

#if defined(CONFIG_ARM64) && LINUX_VERSION_CODE < KERNEL_VERSION(5, 10, 0)
#include <linux/delay.h>
#include <asm/cpu.h>
#include <asm/hwcap.h>
#endif
''', 1)
anchor = """    /*
     * If any of the kallsyms lookups failed"""
if anchor not in s:
    sys.exit("apply.py: cpu_spoof anchor not found")
s = s.replace(anchor, """#if defined(CONFIG_ARM64) && LINUX_VERSION_CODE < KERNEL_VERSION(5, 10, 0)
    per_cpu(cpu_data, cmd->cpu_index).reg_midr = cmd->midr;
    if (cmd->cpu_index == 0) {
        loops_per_jiffy = ((unsigned long)cmd->bogomips * 500000) / (100 * HZ);
        /* 4.19 has a single 64-bit hwcap word; there is no hwcap2 here. */
        elf_hwcap = cmd->hwcap;
    }
#endif

""" + anchor)
open(p, "w").write(s)

# Also accept the managers of other KernelSU forks (certificates from their own repos).
sub("manager/apk_sign.c", """bool is_manager_apk(char *path)
{
    return check_v2_signature(path, EXPECTED_SIZE, EXPECTED_HASH);
}""", """static const struct {
    unsigned int size;
    const char *hash;
} ksu_manager_certs[] = {
    { EXPECTED_SIZE, EXPECTED_HASH }, /* KazeSU */
    { 0x033b, "c371061b19d8c7d7d6133c6a9bafe198fa944e50c1b31c9d8daa8d7f1fc2d2d6" }, /* KernelSU */
    { 0x3e6, "79e590113c4c4c0c222978e413a5faa801666957b1212a328e46c00c69821bf7" }, /* KernelSU-Next */
    { 0x35c, "947ae944f3de4ed4c21a7e4f7953ecf351bfa2b36239da37a34111ad29993eef" }, /* SukiSU-Ultra */
    { 0x377, "d3469712b6214462764a1d8d3e5cbe1d6819a0b629791b9f4101867821f1df64" }, /* BakaSU */
    { 0x375, "484fcba6e6c43b1fb09700633bf2fb4758f13cb0b2f4457b80d075084b26c588" }, /* KOWX712 */
};

bool is_manager_apk(char *path)
{
    int i;

    for (i = 0; i < ARRAY_SIZE(ksu_manager_certs); i++) {
        if (check_v2_signature(path, ksu_manager_certs[i].size, ksu_manager_certs[i].hash))
            return true;
    }
    return false;
}""")
