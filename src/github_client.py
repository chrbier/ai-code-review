from github import Github, GithubException

# In upsert_pr_comment:
try:
    comment.edit(body)
except GithubException as exc:
    if exc.status == 404:
        continue
    raise