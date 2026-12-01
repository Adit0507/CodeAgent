## CodeAgent

Building an agent that can understand and answer any questions about any public GitHub repository.

The idea is simple: provide a GitHub URL, ask questions like "Where is this function called?" or "How does this module work?", and get answers backed by file-level citations that link to the exact commit.

### Progress so far


#### 1. Repository ingestion

Resolve the repository URL to a commit SHA using the GitHub API.

Download a single tarball instead of cloning the entire repository.

Pin every snapshot to a commit, ensuring citations remain reproducible.

#### 2. Safe archive extraction

Instead of blindly trusting extractall(), every archive entry is validated before extraction. Symlinks, absolute paths, and directory traversal attempts (../) are rejected.

#### 3. Repository filtering

Exclude dependencies, vendored code, build artifacts, lockfiles, binaries, and generated or minified files. The goal is to retain the source code that actually matters.

#### 4. Repository size limits
A flat 20K-line limit was unnecessarily rejecting repositories like Flask and Click because documentation and tests were counted alongside source code.

I changed this to:

<b>20K lines of code

60K lines overall
</b>
Flask now passes, while FastAPI (with approximately 38K lines of code) is rejected with a clear explanation<b>(check the screenshot below)</b>

#### 5. Atomic caching

Each repository snapshot is built in a temporary directory and renamed into its final location only after successful completion. This prevents incomplete snapshots from being left behind if something crashes.

<img src="/assets/ingest.png"> </img>
