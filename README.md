# CodeAgent

Building an agent that can understand and answer any questions about any public GitHub repository.

The idea is simple: provide a GitHub URL, ask questions like "Where is this function called?" or "How does this module work?", and get answers backed by file-level citations that link to the exact commit.

## Architecture Diagram 
<img src="./assets/architecture-diagram.png" />


## Progress so far

### 1. Ingestion

#### a. Repository ingestion

Resolve the repository URL to a commit SHA using the GitHub API.

Download a single tarball instead of cloning the entire repository.

Pin every snapshot to a commit, ensuring citations remain reproducible.

#### b. Safe archive extraction

Instead of blindly trusting extractall(), every archive entry is validated before extraction. Symlinks, absolute paths, and directory traversal attempts (../) are rejected.

#### c. Repository filtering

Exclude dependencies, vendored code, build artifacts, lockfiles, binaries, and generated or minified files. The goal is to retain the source code that actually matters.

#### d. Repository size limits
A flat 20K-line limit was unnecessarily rejecting repositories like Flask and Click because documentation and tests were counted alongside source code.

I changed this to:

<b>20K lines of code

60K lines overall
</b>
Flask now passes, while FastAPI (with approximately 38K lines of code) is rejected with a clear explanation<b>(check the screenshot below)</b>

#### e. Atomic caching

Each repository snapshot is built in a temporary directory and renamed into its final location only after successful completion. This prevents incomplete snapshots from being left behind if something crashes.

<img src="/assets/ingest.png"> </img>

### 2. Tools

#### a. List Directory

Listing the total no. of lines in all code files

<img src="/assets/tools_list directory.png"> </img>

#### b. Read file

With this tool you can read a specific code file by specifying the start and end line no.
<img src="/assets/tools_read file.png"> </img>

#### c. Search Code
Search a specifc code, by entering it in the query and in result, see all the instances of where it is present.
<img src="/assets/tools_search code.png"> </img>

#### d. Get function definition
See the function definition for a specific funtion using this command.
<img src="/assets/tools_func definition.png"> </img>


