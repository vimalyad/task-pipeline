# Vendor the task repo here

This folder holds the task's source tree (`environment/repo/`). Replace this
placeholder with the actual repo — from the task root:

```sh
rm environment/repo/placeholder.md
git clone <git url> environment/repo
```

The Dockerfile copies `repo/` into the image and flattens history at build
time, so the agent never sees the upstream git history. The repo (incl. its
`.git`) ships with the submission so the build is reproducible.
