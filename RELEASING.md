# Releasing termux-cf-adb

This project uses [PyPI Trusted Publishing](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/)
with GitHub Actions. Never commit API tokens, passwords, private keys or device details.

## One-time setup by the repository owner

Register and verify a PyPI account, enable two-factor authentication, then add a pending publisher under [Publishing](https://pypi.org/manage/account/publishing/).

| Field | Value |
| --- | --- |
| PyPI project name | termux-cf-adb |
| GitHub owner | jiaozihan1314-creator |
| Repository name | qiuhan |
| Workflow name | publish.yml |
| Environment name | pypi |

If the project already exists and you own it, configure the publisher in its project settings instead. Do not attempt to publish into someone else's project. In repository Settings → Environments, restrict the `pypi` environment to the `main` branch and consider a required maintainer review.

## Release process

1. Update both the package metadata and module version, and the changelog. Review the PR and passing CI; do not claim real-device verification if unavailable.
2. Merge the reviewed version to `main`.
3. In Actions → Publish package → Run workflow, select `main`, leave **publish** unchecked for a build-only run, and verify the generated artifacts.
4. When ready to release, run the same workflow on `main` with **publish** checked. This uploads to production PyPI only after the tests and package validation pass.
5. Verify the version on the [PyPI project page](https://pypi.org/project/termux-cf-adb/), smoke-test a fresh installation, and create the matching GitHub tag/release. PyPI versions cannot be overwritten, so use a new version if a published release needs a fix.
