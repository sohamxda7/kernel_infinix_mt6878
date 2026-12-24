# Changelog

One entry per release. Everything not listed stays as it was in the release before.

## 6.1.196-20261224-2

The kernel has a name now: **Predator**. Same kernel code as Release 1.

- `uname -r` ends in **-Predator**
- **Safer zip:** it saves your current `boot` to `/sdcard/Predator`, reads back what it wrote, and puts the old image back
  if the two differ
- **Root code gets a human check:** new BakaSU and SUSFS versions go out only after a person has approved them. New Linux
  versions still come by themselves

## 6.1.196-20261224

Release 1: Google's newest kernel, rooted, tuned for battery and speed.

- **Linux 6.1.196**, the newest Google `android14-6.1-lts`, built with **ThinLTO** and **Google's AutoFDO profile**
- **BakaSU v1.0.0** and **SUSFS v2.4.0** built in, all hiding features included
- **Battery:** lazy RCU on all cores, waits that no longer disturb suspend, short alarms keep the phone awake only as
  long as needed, KFENCE no longer wakes idle cores
- **Speed:** faster GPU wake-up, cheaper file opens, access checks, epoll and signals, better load estimates for the
  scheduler
- **Memory:** the latest MGLRU work, apps give memory back under their own lock, closed apps are cleaned up faster
- **Storage:** realtime requests first on UFS, correct read-ahead, lighter FUSE and f2fs paths
- **Network:** BBR by default, ACKs are batched on fast downloads, prompt cleanup when a connection changes
- **Fixes ahead of 6.1.197:** TCP, multicast, RCU, FUSE and wakeup source bugs that could corrupt memory, hang or crash
- 59 patches from Google, mainline Linux and the community, each with its original author
