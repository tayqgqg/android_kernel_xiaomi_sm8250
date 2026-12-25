// SPDX-License-Identifier: GPL-2.0
/* Glue between the in-tree SUSFS (fs/susfs.c) and KazeSU. Adapted from BakaSU. */
#include <linux/cred.h>
#include <linux/err.h>
#include <linux/file.h>
#include <linux/fs.h>
#include <linux/jump_label.h>
#include <linux/namei.h>
#include <linux/sched.h>
#include <linux/security.h>
#include <linux/susfs.h>
#include <linux/susfs_def.h>
#include <linux/uaccess.h>
#include <linux/workqueue.h>

#include "klog.h"
#include "ksu.h"
#include "policy/allowlist.h"
#include "runtime/ksud.h"
#include "selinux/selinux.h"
#include "feature/sucompat.h"

extern struct work_struct susfs_extra_works;

DEFINE_STATIC_KEY_TRUE(ksu_is_init_rc_hook_enabled);
DEFINE_STATIC_KEY_TRUE(ksu_is_input_hook_enabled);

static void stop_init_rc_fn(struct work_struct *w)
{
    static_branch_disable(&ksu_is_init_rc_hook_enabled);
}
static DECLARE_WORK(stop_init_rc_work, stop_init_rc_fn);

static void stop_input_fn(struct work_struct *w)
{
    static_branch_disable(&ksu_is_input_hook_enabled);
}
static DECLARE_WORK(stop_input_work, stop_input_fn);

void ksu_susfs_stop_init_rc_hook(void)
{
    schedule_work(&stop_init_rc_work);
}

void ksu_susfs_stop_input_hook(void)
{
    schedule_work(&stop_input_work);
}

static bool susfs_ksud_exists(void)
{
    const struct cred *old = override_creds(ksu_cred);
    struct path path;
    bool found = !kern_path(KSUD_PATH, 0, &path);

    if (found)
        path_put(&path);
    revert_creds(old);
    return found;
}

/* fs/open.c and fs/stat.c pass a kernel struct filename, not a user pointer. */
static void redirect_su_to_sh(struct filename **filename)
{
    static const char su[] = "/system/bin/su";
    static const char sh[] = "/system/bin/sh";

    if (!static_branch_likely(&ksu_su_compat_enabled))
        return;
    if (IS_ERR_OR_NULL(*filename) || !(*filename)->name)
        return;
    if (!ksu_is_allow_uid_for_current(current_uid().val))
        return;
    if (likely(strcmp((*filename)->name, su)))
        return;
    if (susfs_ksud_exists())
        memcpy((void *)(*filename)->name, sh, sizeof(sh));
}

int ksu_handle_faccessat(int *dfd, struct filename **filename, int *mode, int *flags)
{
    redirect_su_to_sh(filename);
    return 0;
}

int ksu_handle_stat(int *dfd, struct filename **filename, int *flags)
{
    redirect_su_to_sh(filename);
    return 0;
}

/* fs/exec.c treats 0 as "this is an su session". */
int ksu_handle_execveat_sucompat(int *fd, struct filename **filename_ptr, void *argv, void *envp, int *flags)
{
    return ksu_handle_execveat(fd, filename_ptr, argv, envp, flags);
}

int ksu_handle_post_execveat_sucompat(int *fd, struct filename **filename_ptr, void *argv, void *envp, int *flags,
                                      int *retval)
{
    return 0;
}

int ksu_handle_susfs_cmd(unsigned int cmd, void __user **arg)
{
    switch (cmd) {
#ifdef CONFIG_KSU_SUSFS_SUS_PATH
    case CMD_SUSFS_ADD_SUS_PATH: susfs_add_sus_path(arg); break;
    case CMD_SUSFS_ADD_SUS_PATH_LOOP: susfs_add_sus_path_loop(arg); break;
    case CMD_SUSFS_SET_SUS_PATH_UID_FILTER: susfs_set_sus_path_uid_filter(arg); break;
#endif
#ifdef CONFIG_KSU_SUSFS_SUS_MOUNT
    case CMD_SUSFS_HIDE_SUS_MNTS_FOR_NON_SU_PROCS: susfs_set_hide_sus_mnts_for_non_su_procs(arg); break;
#endif
#ifdef CONFIG_KSU_SUSFS_SUS_KSTAT
    case CMD_SUSFS_ADD_SUS_KSTAT:
    case CMD_SUSFS_ADD_SUS_KSTAT_STATICALLY: susfs_add_sus_kstat(arg); break;
    case CMD_SUSFS_UPDATE_SUS_KSTAT: susfs_update_sus_kstat(arg); break;
#endif
#ifdef CONFIG_KSU_SUSFS_SPOOF_UNAME
    case CMD_SUSFS_SET_UNAME: susfs_set_uname(arg); break;
#endif
#ifdef CONFIG_KSU_SUSFS_ENABLE_LOG
    case CMD_SUSFS_ENABLE_LOG: susfs_enable_log(arg); break;
#endif
#ifdef CONFIG_KSU_SUSFS_SPOOF_CMDLINE_OR_BOOTCONFIG
    case CMD_SUSFS_SET_CMDLINE_OR_BOOTCONFIG: susfs_set_cmdline_or_bootconfig(arg); break;
#endif
#ifdef CONFIG_KSU_SUSFS_OPEN_REDIRECT
    case CMD_SUSFS_ADD_OPEN_REDIRECT: susfs_add_open_redirect(arg); break;
#endif
#ifdef CONFIG_KSU_SUSFS_SUS_MAP
    case CMD_SUSFS_ADD_SUS_MAP: susfs_add_sus_map(arg); break;
#endif
#ifdef CONFIG_KSU_SUSFS_PRIORITY_UID_FILTER
    case CMD_SUSFS_SET_PRIORITY_UID_FILTER: susfs_set_priority_uid_filter(arg); break;
#endif
    case CMD_SUSFS_ENABLE_AVC_LOG_SPOOFING: susfs_set_avc_log_spoofing(arg); break;
    case CMD_SUSFS_SHOW_ENABLED_FEATURES: susfs_get_enabled_features(arg); break;
    case CMD_SUSFS_SHOW_VARIANT: susfs_show_variant(arg); break;
    case CMD_SUSFS_SHOW_VERSION: susfs_show_version(arg); break;
    }
    return 0;
}

/* SELinux helpers that fs/susfs.c and security/selinux expect from the root driver. */
u32 susfs_ksu_sid = 0;
u32 susfs_priv_app_sid = 0;

void ksu_susfs_cache_sid(void)
{
    static const char ksu_ctx[] = KERNEL_SU_CONTEXT;
    static const char priv_ctx[] = "u:r:priv_app:s0:c512,c768";

    if (security_secctx_to_secid(ksu_ctx, strlen(ksu_ctx), &susfs_ksu_sid))
        susfs_ksu_sid = 0;
    if (security_secctx_to_secid(priv_ctx, strlen(priv_ctx), &susfs_priv_app_sid))
        susfs_priv_app_sid = 0;
}

bool susfs_is_current_ksu_domain(void)
{
    return is_ksu_domain();
}
