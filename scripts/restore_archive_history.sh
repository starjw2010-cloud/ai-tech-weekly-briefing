#!/usr/bin/env bash
# 예전 워크플로가 매일 force push 로 덮어쓴 briefing-archive 스냅샷을 되살려
# 아카이브 브랜치(기본 briefing-history)에 날짜순으로 쌓습니다.
#
#   usage: scripts/restore_archive_history.sh [원본 브랜치=briefing-archive]
#   필요: gh (GH_TOKEN), git remote 'origin'
#
# - GitHub 저장소 활동 로그(/activity)에 남은 force push 의 커밋 SHA 를 하나씩 받아
#   raw_cache/, briefings/, card_brief/ 를 복원하고, 원래 커밋 시각·메시지로 커밋합니다.
# - 이미 복원한 SHA 는 커밋 본문의 'Restored-From:' 표시로 건너뛰므로 여러 번 실행해도 안전합니다.
#   (워크플로가 매 실행마다 호출 → PR 병합 전까지 쌓인 스냅샷도 자동 복원)
# ※ 두 저장소(worldwide-morning-briefing / ai-tech-weekly-briefing)에 같은 파일이 있습니다.
set -euo pipefail

SRC="${1:-briefing-archive}"
DST="${ARCHIVE_BRANCH:-briefing-history}"
REPO="${GITHUB_REPOSITORY:-$(gh repo view --json nameWithOwner -q .nameWithOwner)}"

git config user.name >/dev/null 2>&1 || git config user.name "briefing-bot"
git config user.email >/dev/null 2>&1 || git config user.email "actions@github.com"

# 오래된 것부터
SHAS=$(gh api "repos/${REPO}/activity?ref=${SRC}&per_page=100" --paginate --jq '.[].after' | tac)
if [ -z "$SHAS" ]; then
  echo "[restore] ${SRC} 활동 기록 없음 — 할 일 없음"
  exit 0
fi

WT=$(mktemp -d)
rmdir "$WT"
if git ls-remote --exit-code --heads origin "$DST" >/dev/null 2>&1; then
  git fetch -q origin "$DST"
  git worktree add -q --detach "$WT" FETCH_HEAD
  DONE=$(git -C "$WT" log --format=%B | sed -n 's/^Restored-From: //p')
else
  git worktree add -q --detach "$WT" HEAD
  git -C "$WT" checkout -q --orphan "restore-tmp-$$"
  git -C "$WT" rm -rqf . >/dev/null 2>&1 || true
  DONE=""
fi
cleanup() { git worktree remove --force "$WT" >/dev/null 2>&1 || true; }
trap cleanup EXIT

restored=0
for s in $SHAS; do
  [ "$s" = "0000000000000000000000000000000000000000" ] && continue
  if printf '%s\n' "$DONE" | grep -qx "$s"; then continue; fi
  if ! git cat-file -e "${s}^{commit}" 2>/dev/null; then
    git fetch -q origin "$s" 2>/dev/null || { echo "[restore][WARN] $s 를 받을 수 없어 건너뜀"; continue; }
  fi
  paths=$(git ls-tree --name-only "$s" -- raw_cache briefings card_brief)
  [ -n "$paths" ] || continue
  # shellcheck disable=SC2086
  git -C "$WT" checkout "$s" -- $paths
  git -C "$WT" add -A
  subj=$(git log -1 --format=%s "$s")
  when=$(git log -1 --format=%aI "$s")
  GIT_COMMITTER_DATE="$when" git -C "$WT" commit -q --allow-empty --date "$when" \
    -m "restore: ${subj}" -m "Restored-From: ${s}"
  restored=$((restored + 1))
done

if [ "$restored" -eq 0 ]; then
  echo "[restore] 새로 복원할 스냅샷 없음"
  exit 0
fi
git -C "$WT" push -q origin "HEAD:refs/heads/${DST}"
echo "[restore] ${restored}개 스냅샷을 ${DST} 에 복원했습니다."
