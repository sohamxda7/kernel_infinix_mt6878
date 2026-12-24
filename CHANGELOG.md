# Changelog

One entry per release. Everything not listed stays as it was in the release before.

## 6.1.196-20261224

The first release: Google's kernel, rooted and tuned for sleep.

- **Linux 6.1.196**, the newest Google `android14-6.1-lts`, built with **ThinLTO**
- **BakaSU v1.0.0** and **SUSFS v2.4.0** built in, all hiding features included
- **BBR** is the default, extended attributes on tmpfs for module managers
- **Sleep:** lazy, offloaded RCU on all cores; epoll, poll, select and FUSE waits no longer disturb suspend; KFENCE
  no longer interrupts every core
- **Memory:** four MGLRU and page cache changes, with work from Xiaomi, Google and MIT
- **Ahead of 6.1.197:** seven fixes picked early: three TCP bugs that could corrupt memory or crash the kernel, two
  in RCU, one each in FUSE and UFS storage
- 18 upstream commits, each with its original author
