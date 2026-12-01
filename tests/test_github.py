from app.errors import (
    GitHubUnavailable, GitHubRateLimited, InvalidRepoURL, RefNotFound,RepoNotFound,RepoTooLarge
)
import asyncio
import httpx
import pytest
from app.ingest.github import GithubClient, RepoRef,ResolvedRepo, parse_github_url

SHA = "a" * 40

@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://github.com/psf/requests", RepoRef("psf", "requests")),
        ("https://github.com/psf/requests/", RepoRef("psf", "requests")),
        ("https://github.com/psf/requests.git", RepoRef("psf", "requests")),
        ("http://www.github.com/psf/requests", RepoRef("psf", "requests")),
        ("github.com/psf/requests", RepoRef("psf", "requests")),
        ("  https://github.com/psf/requests  ", RepoRef("psf", "requests")),
        ("git@github.com:psf/requests.git", RepoRef("psf", "requests")),
        ("https://github.com/psf/requests/tree/v2.31.0", RepoRef("psf", "requests", "v2.31.0")),
        ("https://github.com/psf/requests/tree/main/src/requests", RepoRef("psf", "requests", "main")),
        ("https://github.com/psf/requests/blob/main/setup.py", RepoRef("psf", "requests", "main")),
        (f"https://github.com/psf/requests/commit/{SHA}", RepoRef("psf", "requests", SHA)),
        ("https://github.com/psf/requests/issues/123", RepoRef("psf", "requests")),
        ("https://github.com/a-b/c.d_e", RepoRef("a-b", "c.d_e")),
    ],
)

def test_parse_valid(url,expected):
    assert parse_github_url(url)==expected

@pytest.mark.parametrize(
    "url",
    [
        "",
        "   ",
        "https://gitlab.com/psf/requests",
        "https://github.com.evil.com/psf/requests",
        "https://github.com/psf",
        "https://github.com/",
        "ftp://github.com/psf/requests",
        "psf/requests",
        "https://github.com/-bad/repo",
        "https://github.com/psf/..",
        "https://github.com/psf/re%20quests",
        "git@gitlab.com:psf/requests.git",
    ],
)
def test_parse_invalid(url):
    with pytest.raises(InvalidRepoURL):
        parse_github_url(url)

def test_explicit_ref_overrides_url_ref():
    assert parse_github_url("https://github.com/o/r/tree/main", ref="feature/x").ref == "feature/x"

# client
def fake_github(routes: dict, calls:list| None= None)-> httpx.MockTransport:
    def handler(req: httpx.request)-> httpx.Response:
        if calls is not None:
            calls.append(req)
        route =routes.get(req.url.path)
        if route is None:
            return httpx.Response(404, json={"message": "Not Found"})
        if callable(route):
            return route(req)
        status, body, headers = (route + ({},))[:3]
        if isinstance(body, (dict, list)):
            return httpx.Response(status, json=body, headers=headers)
        return httpx.Response(status, content=body if isinstance(body, bytes) else body.encode(), headers=headers)

    return httpx.MockTransport(handler)

META = {"name": "Requests", "owner": {"login": "PSF"}, "default_branch": "main", "private": False}


def run(coro):
    return asyncio.run(coro)


async def _resolve(routes, ref=RepoRef("psf", "requests"), calls=None, **kw):
    async with GithubClient(transport=fake_github(routes, calls), **kw) as gh:
        return await gh.resolve(ref)


def test_resolve_default_branch_uses_canonical_names():
    calls = []
    routes = {
        "/repos/psf/requests": (200, META),
        "/repos/PSF/Requests/commits/main": (200, SHA),
    }
    r = run(_resolve(routes, calls=calls))
    assert r == ResolvedRepo(owner="PSF", repo="Requests", ref="main", sha=SHA)
    assert calls[1].headers["accept"] == "application/vnd.github.sha"


def test_resolve_explicit_ref_with_slash():
    routes = {
        "/repos/psf/requests": (200, META),
        "/repos/PSF/Requests/commits/feature/x": (200, SHA),
    }
    assert run(_resolve(routes, ref=RepoRef("psf", "requests", "feature/x"))).ref == "feature/x"


def test_resolve_caches_within_ttl():
    calls = []
    routes = {"/repos/psf/requests": (200, META), "/repos/PSF/Requests/commits/main": (200, SHA)}

    async def go():
        async with GithubClient(transport=fake_github(routes, calls)) as gh:
            await gh.resolve(RepoRef("psf", "requests"))
            await gh.resolve(RepoRef("PSF", "Requests"))  

    run(go())
    assert len(calls) == 2  # one meta + one sha call, not four


def test_resolve_missing_repo():
    with pytest.raises(RepoNotFound):
        run(_resolve({}))


def test_resolve_private_repo_refused():
    routes = {"/repos/psf/requests": (200, {**META, "private": True})}
    with pytest.raises(RepoNotFound, match="private"):
        run(_resolve(routes))


def test_resolve_bad_ref():
    routes = {
        "/repos/psf/requests": (200, META),
        "/repos/PSF/Requests/commits/nope": (422, {"message": "No commit found for SHA: nope"}),
    }
    with pytest.raises(RefNotFound):
        run(_resolve(routes, ref=RepoRef("psf", "requests", "nope")))


def test_resolve_empty_repo():
    routes = {
        "/repos/psf/requests": (200, META),
        "/repos/PSF/Requests/commits/main": (409, {"message": "Git Repository is empty."}),
    }
    with pytest.raises(RepoNotFound, match="empty"):
        run(_resolve(routes))


def test_rate_limit():
    routes = {"/repos/psf/requests": (403, {"message": "API rate limit exceeded"}, {"x-ratelimit-remaining": "0"})}
    with pytest.raises(GitHubRateLimited):
        run(_resolve(routes))


def test_server_error():
    routes = {"/repos/psf/requests": (500, {"message": "boom"})}
    with pytest.raises(GitHubUnavailable):
        run(_resolve(routes))


def test_network_error():
    def boom(request):
        raise httpx.ConnectError("no route")

    with pytest.raises(GitHubUnavailable):
        run(_resolve({"/repos/psf/requests": boom}))


def test_token_sent_as_bearer():
    calls = []
    routes = {"/repos/psf/requests": (200, META), "/repos/PSF/Requests/commits/main": (200, SHA)}
    run(_resolve(routes, calls=calls, token="t0k"))
    assert calls[0].headers["authorization"] == "Bearer t0k"


# ---- download ------------------------------------------------------------------

REPO = ResolvedRepo("PSF", "Requests", "main", SHA)


async def _download(routes, dest, max_bytes):
    async with GithubClient(transport=fake_github(routes)) as gh:
        return await gh.download_tarball(REPO, dest, max_bytes=max_bytes)


def test_download_follows_redirect(tmp_path):
    routes = {
        f"/repos/PSF/Requests/tarball/{SHA}": (302, b"", {"location": f"https://codeload.github.com/PSF/Requests/legacy.tar.gz/{SHA}"}),
        f"/PSF/Requests/legacy.tar.gz/{SHA}": (200, b"x" * 1000),
    }
    dest = tmp_path / "r.tar.gz"
    assert run(_download(routes, dest, 10_000)) == 1000
    assert dest.read_bytes() == b"x" * 1000


def test_download_over_limit(tmp_path):
    routes = {f"/repos/PSF/Requests/tarball/{SHA}": (200, b"x" * 5000)}
    with pytest.raises(RepoTooLarge):
        run(_download(routes, tmp_path / "r.tar.gz", 1000))


def test_download_404(tmp_path):
    with pytest.raises(RepoNotFound):
        run(_download({}, tmp_path / "r.tar.gz", 1000))
