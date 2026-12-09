#!/usr/bin/env bash
# 날짜별 산출물을 아카이브 브랜치에 "누적" 커밋합니다 (force push 없음).
#
#   usage: scripts/archive_to_history.sh "<커밋 메시지>" <경로1> [경로2 ...]
#   예)    scripts/archive_to_history.sh "chore: 2026-12-10 아카이빙" raw_cache briefings card_brief
#
# - 아카이브 브랜치: $ARCHIVE_BRANCH (기본 briefing-history). 없으면 데이터 전용 orphan 브랜치로 만듭니다.
# - 별도 worktree 에서 작업하므로 현재 체크아웃(main)은 건드리지 않습니다.
# - 다른 실행과 push 가 겹치면 최신 브랜치를 다시 받아 최대 3회 재시도합니다.
# ※ 두 저장소(worldwide-morning-briefing / ai-tech-weekly-briefing)에 같은 파일이 있습니다.
set -euo pipefail

BRANCH="${ARCHIVE_BRANCH:-briefing-history}"
MSG="${1:?커밋 메시지를 주세요}"
shift
[ "$#" -gt 0 ] || { echo "아카이브할 경로를 1개 이상 주세요" >&2; exit 2; }

git config user.name >/dev/null 2>&1 || git config user.name "briefing-bot"
git config user.email >/dev/null 2>&1 || git config user.email "actions@github.com"

STAGE=$(mktemp -d)
for p in "$@"; do
  if [ -e "$p" ]; then
    mkdir -p "$STAGE/$(dirname "$p")"
    cp -r "$p" "$STAGE/$(dirname "$p")/"
  fi
done

for attempt in 1 2 3; do
  WT=$(mktemp -d)
  rmdir "$WT"
  if git ls-remote --exit-code --heads origin "$BRANCH" >/dev/null 2>&1; then
    git fetch -q origin "$BRANCH"
    git worktree add -q --detach "$WT" FETCH_HEAD
  else
    git worktree add -q --detach "$WT" HEAD
    git -C "$WT" checkout -q --orphan "archive-tmp-$$-$attempt"
    git -C "$WT" rm -rqf . >/dev/null 2>&1 || true
  fi

  cp -r "$STAGE"/. "$WT"/
  git -C "$WT" add -A
  if git -C "$WT" diff --cached --quiet; then
    echo "[archive] 변경 없음 — 커밋 생략"
    git worktree remove --force "$WT"
    exit 0
  fi
  git -C "$WT" commit -q -m "$MSG"
  if git -C "$WT" push -q origin "HEAD:refs/heads/$BRANCH"; then
    echo "[archive] $BRANCH 에 누적 커밋 완료: $(git -C "$WT" rev-parse --short HEAD)"
    git worktree remove --force "$WT"
    exit 0
  fi
  echo "[archive][WARN] push 충돌 — 최신 브랜치로 다시 시도 ($attempt/3)" >&2
  git worktree remove --force "$WT"
  sleep $((attempt * 5))
done
echo "[archive][ERROR] $BRANCH push 3회 실패" >&2
exit 1
