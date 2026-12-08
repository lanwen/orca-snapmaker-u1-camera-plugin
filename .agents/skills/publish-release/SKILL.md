---
name: publish-release
description: Publish the pending release after user approval, then verify GitHub and Orca Cloud publication.
---

# Publish release

1. **Draft.** Follow [Find the release PR](../prepare-release/SKILL.md#find-the-release-pr) and [Prepare public notes](../prepare-release/SKILL.md#prepare-public-notes).
   Save the draft in **Public notes** with the review checkbox unchecked.
2. **Get approval.** Show the PR link, version, and exact saved public notes.
   Ask for explicit approval to check the box and squash-merge.
   If the release head, version, public notes, generated notes, or suggestions change before merge, review the draft and get fresh approval.
3. **Merge.** After approval, check the review box on the same open, ready PR.
   Wait for the `pr-policy.yml` run triggered by the checkbox edit and for all required checks to pass.
   Confirm the PR still matches what the user approved, then squash-merge with `--match-head-commit <approved-head-sha>`.
4. **Follow up ten minutes after the confirmed merge.** Verify that the GitHub release tag points to the merge commit and that the release contains the approved public notes, plugin asset, and `SHA256SUMS`.
   Check the `publish` job in `release.yml` and the `publish-cloud` job in `publish-orcacloud.yml` for that release.
   Report both publication outcomes with the PR, release, and workflow links.
   If publication is still pending, report progress at ten minutes and keep checking until it finishes or a blocker prevents verification.
5. **Prepare screenshots for visible changes.** Once the release is live on GitHub and Orca Cloud, generate fresh screenshots from the published tag if the release changed what users see.
   Use the [README screenshot guide](../../../docs/development.md#readme-screenshots) to capture them.
   Share the generated files and suggest updating the README and the [Orca Cloud listing](https://cloud.orcaslicer.com/app/plugins/shared-plugins/327c4c05-e02e-4377-ade5-cbd107ae92e9).
