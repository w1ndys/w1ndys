#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

API_URL = "https://api.github.com/graphql"
RECENT_HEADING = "### 最近开发"
FEATURED_HEADING = "### 代表项目"
RECENT_HEADER = "| 项目 | 简介 | 栈 |"
FEATURED_HEADER = "| 项目 | 简介 | Stars |"
PROJECT_LIMIT = 10

QUERY = """
query ProfileProjects($login: String!, $first: Int!) {
  user(login: $login) {
    recent: repositories(
      first: $first
      privacy: PUBLIC
      isFork: false
      ownerAffiliations: [OWNER]
      orderBy: {field: PUSHED_AT, direction: DESC}
    ) {
      nodes {
        ...RepositoryFields
      }
    }
    featured: repositories(
      first: $first
      privacy: PUBLIC
      isFork: false
      ownerAffiliations: [OWNER]
      orderBy: {field: STARGAZERS, direction: DESC}
    ) {
      nodes {
        ...RepositoryFields
      }
    }
  }
}

fragment RepositoryFields on Repository {
  name
  nameWithOwner
  url
  description
  pushedAt
  stargazerCount
  primaryLanguage {
    name
  }
}
"""


def fetch_repositories(
    token: str,
    login: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    payload = json.dumps(
        {
            "query": QUERY,
            "variables": {"login": login, "first": 100},
        }
    ).encode("utf-8")
    request = Request(
        API_URL,
        data=payload,
        method="POST",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "w1ndys-profile-readme-updater",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )

    try:
        with urlopen(request, timeout=30) as response:
            body = json.load(response)
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")[:1000]
        raise RuntimeError(f"GitHub API 请求失败（HTTP {error.code}）：{detail}") from error
    except URLError as error:
        raise RuntimeError(f"无法连接 GitHub API：{error.reason}") from error

    if body.get("errors"):
        raise RuntimeError(f"GitHub GraphQL 返回错误：{body['errors']}")

    user = (body.get("data") or {}).get("user")
    if not user:
        raise RuntimeError(f"找不到 GitHub 用户：{login}")

    return user["recent"]["nodes"], user["featured"]["nodes"]


def clean_cell(value: str | None) -> str:
    if not value:
        return "—"
    text = " ".join(value.split())
    return text.replace("\\", "\\\\").replace("|", "\\|")


def select_recent(nodes: list[dict[str, Any]], excluded_repo: str) -> list[dict[str, Any]]:
    eligible = [
        node
        for node in nodes
        if node.get("nameWithOwner", "").casefold() != excluded_repo.casefold()
    ]
    eligible.sort(key=lambda node: node["name"].casefold())
    eligible.sort(
        key=lambda node: (
            node.get("pushedAt") or "",
            node.get("stargazerCount") or 0,
        ),
        reverse=True,
    )
    return eligible[:PROJECT_LIMIT]


def select_featured(nodes: list[dict[str, Any]], excluded_repo: str) -> list[dict[str, Any]]:
    eligible = [
        node
        for node in nodes
        if node.get("nameWithOwner", "").casefold() != excluded_repo.casefold()
    ]
    eligible.sort(key=lambda node: node["name"].casefold())
    eligible.sort(
        key=lambda node: (
            node.get("stargazerCount") or 0,
            node.get("pushedAt") or "",
        ),
        reverse=True,
    )
    return eligible[:PROJECT_LIMIT]


def render_recent(repositories: list[dict[str, Any]]) -> list[str]:
    lines = [RECENT_HEADER, "| --- | --- | --- |"]
    for repository in repositories:
        language = (repository.get("primaryLanguage") or {}).get("name") or "—"
        lines.append(
            f"| [{repository['name']}]({repository['url']}) "
            f"| {clean_cell(repository.get('description'))} "
            f"| {clean_cell(language)} |"
        )
    return lines


def render_featured(repositories: list[dict[str, Any]]) -> list[str]:
    lines = [FEATURED_HEADER, "| --- | --- | --- |"]
    for repository in repositories:
        stars = (
            "![stars](https://img.shields.io/github/stars/"
            f"{repository['nameWithOwner']}?style=flat-square)"
        )
        lines.append(
            f"| [{repository['name']}]({repository['url']}) "
            f"| {clean_cell(repository.get('description'))} "
            f"| {stars} |"
        )
    return lines


def replace_section_table(
    lines: list[str],
    heading: str,
    expected_header: str,
    table: list[str],
) -> None:
    section_start = next(
        (index for index, line in enumerate(lines) if line.strip() == heading),
        None,
    )
    if section_start is None:
        raise RuntimeError(f"README 中找不到章节：{heading}")

    section_end = len(lines)
    for index in range(section_start + 1, len(lines)):
        if re.match(r"^#{1,6}\s", lines[index]):
            section_end = index
            break

    table_start = next(
        (
            index
            for index in range(section_start + 1, section_end)
            if lines[index].strip() == expected_header
        ),
        None,
    )
    if table_start is None:
        raise RuntimeError(f"章节“{heading}”中找不到表头：{expected_header}")

    table_end = table_start
    while table_end < section_end and lines[table_end].lstrip().startswith("|"):
        table_end += 1

    lines[table_start:table_end] = table


def update_readme(
    readme_path: Path,
    recent: list[str],
    featured: list[str],
) -> bool:
    original = readme_path.read_text(encoding="utf-8")
    had_trailing_newline = original.endswith("\n")
    lines = original.splitlines()

    replace_section_table(lines, RECENT_HEADING, RECENT_HEADER, recent)
    replace_section_table(lines, FEATURED_HEADING, FEATURED_HEADER, featured)

    updated = "\n".join(lines)
    if had_trailing_newline:
        updated += "\n"

    if updated == original:
        return False

    readme_path.write_text(updated, encoding="utf-8")
    return True


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="同步 GitHub 主页 README 的项目表格")
    parser.add_argument("--readme", type=Path, default=Path("README.md"))
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        print("缺少 GITHUB_TOKEN 环境变量", file=sys.stderr)
        return 1

    owner = os.environ.get("GITHUB_REPOSITORY_OWNER") or "w1ndys"
    repository = os.environ.get("GITHUB_REPOSITORY") or f"{owner}/{owner}"
    excluded_repo = (
        repository
        if repository.split("/", 1)[0].casefold() == owner.casefold()
        else ""
    )

    try:
        recent_nodes, featured_nodes = fetch_repositories(token, owner)
        recent = render_recent(select_recent(recent_nodes, excluded_repo))
        featured = render_featured(select_featured(featured_nodes, excluded_repo))
        changed = update_readme(args.readme, recent, featured)
    except RuntimeError as error:
        print(error, file=sys.stderr)
        return 1

    print("README.md 已更新" if changed else "README.md 已是最新")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
