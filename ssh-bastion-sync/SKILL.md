---
name: ssh-bastion-sync
description: >-
  Uses the local machine as an SSH bastion to stream-upload and stream-download
  projects, models, and datasets directly between a network-restricted remote
  server and GitHub or Hugging Face—without copying files to local disk or
  storing private keys on the remote server. Use when the user wants to sync
  folders, repos, datasets, or checkpoints on a remote dev/GPU server that
  cannot directly reach GitHub/Hugging Face or lacks a proxy, or when setting
  up SSH agent forwarding and reverse proxy tunneling (`-A` / `-R`).
---

# SSH Bastion Sync (`ssh-bastion-sync`)

Use the local machine's SSH keys and local HTTP/SOCKS proxy to transfer data directly between a restricted remote server and GitHub / Hugging Face with **zero local disk staging** and **no private keys written to the remote host**.

## Core Mechanism

Combine two standard SSH features in one connection:

1. **SSH Agent Forwarding (`-A` / `ForwardAgent yes`)**: Temporarily forwards local SSH keys to the remote host for GitHub (`git@github.com`) and Hugging Face (`git@hf.co`) authentication. Private keys stay on the local machine.
2. **SSH Reverse Port Forwarding (`-R <PORT>:127.0.0.1:<LOCAL_PROXY_PORT>`)**: Exposes the local proxy on the remote host's loopback interface (`127.0.0.1:<PORT>`), allowing remote HTTPS tools (`curl`, `git`, `hf` / `huggingface-cli`, `datasets`, `pip`) to stream directly to and from remote disk.

## Safety & Default Rules

- **Private by default**: Always create new GitHub and Hugging Face repositories as **private** unless the user explicitly asks for public.
- **No secret leakage**: Never print, log, or commit tokens or private keys. Pass tokens via environment variables (e.g., `$HF_TOKEN`) or stdin (`curl -K -`), and avoid persisting plaintext tokens on remote disks unless explicitly requested.
- **Trusted hosts only**: Enable `ForwardAgent yes` only on trusted, isolated remote dev hosts via a dedicated alias (keep the plain base SSH host alias without agent forwarding).
- **Zero local staging**: Never download multi-GB datasets or models to the local machine just to `scp`/`rsync` them to the remote server when streaming via `-A` or `-R` works.

---

## Step 1: One-Time SSH Alias Setup

Keep the base host (e.g., `Host <remote>`) untouched and add a dedicated proxy/bastion alias in `~/.ssh/config` (`chmod 600 ~/.ssh/config`):

```sshconfig
Host <remote>-proxy
    HostName <REMOTE_HOST>
    User <REMOTE_USER>
    Port <REMOTE_PORT>
    IdentityFile ~/.ssh/<LOCAL_KEY>
    AddKeysToAgent yes
    ForwardAgent yes
    RemoteForward <PROXY_PORT> 127.0.0.1:<PROXY_PORT>
    ServerAliveInterval 60
```

### Verify the Bastion Tunnel

Run a quick check from the local machine (use `ssh -n` inside remote scripts so SSH does not consume stdin):

```bash
ssh -o BatchMode=yes -o ExitOnForwardFailure=yes <remote>-proxy '
  ssh-add -l | head -n 1
  ssh -n -T -o BatchMode=yes git@github.com 2>&1 || true
  ssh -n -T -o BatchMode=yes git@hf.co 2>&1 || true
  https_proxy="http://127.0.0.1:<PROXY_PORT>" curl -sI --max-time 8 https://huggingface.co | head -n 1
'
```

Expected results:
- `ssh-add -l` lists the local public key fingerprint.
- `git@github.com` and `git@hf.co` greet the authenticated user.
- `curl` returns `HTTP/1.1 200 Connection established` (or `HTTP/2 200`).

---

## Step 2: Upload a Remote Directory (Streaming, No Local Copy)

### Option A: Upload via SSH (Fastest when port 22 is reachable from remote)

Data flows directly over the remote server's outbound network while only SSH signing uses the local agent:

1. Create the target **private** repository from the local machine (if it does not exist yet):
   - **GitHub**: `gh repo create <owner>/<repo> --private`
   - **Hugging Face**: `POST https://huggingface.co/api/repos/create` with `{"type":"model|dataset","name":"<repo>","private":true}` using `Authorization: Bearer $HF_TOKEN`.
2. Push directly from the remote directory:

```bash
ssh <remote>-proxy '
  cd /path/to/remote/folder
  git init -b main   # if not already a git repo
  git remote add origin git@github.com:<owner>/<repo>.git   # or git@hf.co:<owner>/<repo>
  git add . && git commit -m "upload"
  git push -u origin main
'
```

### Option B: Upload Large Models / Datasets to Hugging Face via Reverse Proxy (HTTPS)

When uploading large artifacts or using `huggingface_hub` / `hf upload` (which requires HTTPS API access):

```bash
ssh <remote>-proxy "
  export http_proxy=http://127.0.0.1:<PROXY_PORT>
  export https_proxy=http://127.0.0.1:<PROXY_PORT>
  export HF_TOKEN=\"\$HF_TOKEN\"
  hf upload <owner>/<repo> /path/to/remote/folder --repo-type model --private
"
```

> Pass `HF_TOKEN` securely (e.g., via stdin or a temporary non-logged environment) rather than embedding it in shell history or remote files.

---

## Step 3: Download to Remote Directory (Streaming, No Local Copy)

### Option A: Clone GitHub / Hugging Face Repo via SSH

```bash
ssh <remote>-proxy '
  git clone git@github.com:<owner>/<repo>.git /path/to/target
  # or
  git clone git@hf.co:<owner>/<repo> /path/to/target
'
```

### Option B: Download Hugging Face Models / Datasets via Reverse Proxy (HTTPS)

```bash
ssh <remote>-proxy '
  export http_proxy=http://127.0.0.1:<PROXY_PORT>
  export https_proxy=http://127.0.0.1:<PROXY_PORT>
  hf download <org>/<model-or-dataset> --repo-type dataset --local-dir /path/to/target
'
```

For gated or private Hugging Face assets, provide `HF_TOKEN` in the remote command environment so authentication succeeds without saving the token to disk.

### Option C: Large Hugging Face Files — Auth via Proxy, Direct CDN Chunked Range Download

For multi-GB models, checkpoints, or datasets, separate the **control plane** (auth/redirect) from the **data plane** (bulk bytes):

- `huggingface.co/.../resolve/...` returns a `302` redirect (~1 KB) to a temporary **signed CDN URL** (e.g., `*.cdn.hf.co`, typically valid ~1 hour). That URL already carries authorization parameters and does **not** need `HF_TOKEN`.
- On many restricted servers, the main `huggingface.co` domain is blocked while the CDN domain (or public S3/object storage hosts) **is directly reachable**.
- Using fixed-size `HTTP Range` chunks (e.g., 16 MiB) avoids `hf_xet` discarding multi-GB buffers on transient SSL handshake timeouts and enables true byte-level resume.

**Machine-independent workflow (probe first, fall back cleanly):**

1. **Fetch only the signed redirect through the reverse proxy** (`allow_redirects=False` / no `-L`, so `HF_TOKEN` is never sent to the CDN):

   ```bash
   ssh <remote>-proxy '
     LOC=$(curl -sI --http1.1 -x "http://127.0.0.1:<PROXY_PORT>" \
       -H "Authorization: Bearer ${HF_TOKEN}" \
       "https://huggingface.co/<owner>/<repo>/resolve/main/<path>" \
       | awk -F": " "tolower(\$1)==\"location\" {gsub(/\r/,\"\",\$2); print \$2}")
     curl -s -o /dev/null -r 0-1048575 --max-time 10 \
       -w "direct_code=%{http_code} speed=%{speed_download} B/s\n" "$LOC"
   '
   ```

   *(Skip the proxy entirely if probing a public S3/CDN asset directly.)*

2. **Route bulk downloads based on the probe result**:
   - **`direct_code=206` with good throughput**: Run 8–16 concurrent workers directly from the remote host against the signed URL with `Range: bytes=<start>-<end>` (no proxy). This bypasses local proxy/VPN bandwidth limits completely.
   - **Timeout, connection failure, or `403`**: The server has no direct CDN egress or the signed URL is IP-bound to the proxy egress; run the same chunked `Range` workers through `http://127.0.0.1:<PROXY_PORT>` (or retry periodically via proxy as fallback).

3. **Write in place and verify**:
   - Preallocate `<dst>.pdl`, write each verified chunk with `os.pwrite(fd, buf, start)`, and record finished chunk indices in `<dst>.chunks.json` (resumable across disconnects with zero concatenation copy).
   - If a chunk returns `401`/`403` (signed URL expired), re-request the `302` redirect through the reverse proxy and keep going. Keep the `<remote>-proxy` SSH tunnel open while refreshing redirects.
   - Verify the full-file SHA256 (against a published checksum list when available) before atomically renaming `<dst>.pdl` to `<dst>`.

---

## Troubleshooting

- **Remote `ssh-add -l` fails (`Could not open a connection to your authentication agent`)**: Load the key locally first (`ssh-add ~/.ssh/<LOCAL_KEY>`) and confirm `ForwardAgent yes` is set.
- **Reverse port forwarding fails (`Warning: remote port forwarding failed`)**: Another session is already binding `<PROXY_PORT>` on the remote host; either reuse the existing tunnel or pick a different remote port (`-R <ALT_PORT>:127.0.0.1:<LOCAL_PROXY_PORT>`).
- **Commands inside `ssh ... <<EOF` exit early**: Nested `ssh` commands read from stdin by default; always add `-n` (or `< /dev/null`) to nested `ssh` calls.
- **Slow transfers on HTTPS tunnel**: Reverse-proxied HTTPS traffic is bounded by the local-to-remote SSH bandwidth. Prefer SSH (`git@github.com` / `git@hf.co`) when port 22 is directly reachable, or probe direct CDN / S3 `HTTP Range` downloads (Step 3, Option C) so bulk bytes bypass the local machine completely.
- **`hf_xet` discards multi-GB progress on SSL timeout**: On unstable proxy links, `hf_xet` may drop an incomplete large file after repeated handshake/token timeouts. Set `HF_HUB_DISABLE_XET=1` or switch to fixed-chunk `HTTP Range` downloads with `.chunks.json` tracking and SHA256 verification (Step 3, Option C).
- **Direct CDN probe fails or returns `403`**: Not all restricted hosts can reach `*.cdn.hf.co` directly, and some signed URLs enforce egress-IP matching. Fall back to chunked `HTTP Range` through `http://127.0.0.1:<PROXY_PORT>` rather than assuming direct CDN access works on every machine.
