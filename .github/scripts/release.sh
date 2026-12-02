#!/usr/bin/env bash
# 버전 릴리스 (2026-11-27)
#   main: 머지마다 정식 버전. 처음 v1.0.0, 그다음 패치 번호만 하나씩 (v1.0.1, v1.0.2 ...)
#         코드가 똑같은(트리가 같은) dev 사전 릴리스를 찾아 그 DEV 이미지를 "검증 이미지"로 적는다 (2026-12-01).
#         main에만 있는 변경이 있으면 짝이 없어 진행되지 않는다. 짝이 아직 없으면 기다리지 않고 끝내고,
#         같은 코드의 dev release가 끝날 때 main release를 다시 부른다 (2026-12-02, 늦게 끝나는 쪽이 이어서 처리)
#         2026-12-02부터 정식 릴리스 때만 서버(DEV, 지금의 운영 서버)에 배포한다. release 작업이 이 버전으로 배포 PR을 만든다
#   dev:  배포하지 않는다. DEV 이미지마다 <다음 정식 버전>-dev.<순번> 사전 릴리스 (v1.0.1-dev.1, v1.0.1-dev.2 ...)
#         DEV ECR 이미지에도 같은 버전 태그를 더한다 (배포는 지금처럼 digest로)
#
#   bash release.sh dev|main          실제 릴리스
#   DRY_RUN=1 bash release.sh dev     버전만 계산해 출력 (git 태그만 읽음)
set -euo pipefail
mode=${1:?usage: release.sh dev|main}
[[ "$mode" == dev || "$mode" == main ]] || { echo "::error::mode must be dev or main" >&2; exit 1; }
sha=${GITHUB_SHA:-$(git rev-parse HEAD)}

if [[ -z "${DRY_RUN:-}" ]]; then
  git fetch --quiet --force --tags origin
fi

# 가장 높은 정식 버전 (vX.Y.Z). 없으면 다음 버전은 1.0.0
# 1.0.0보다 낮은 예전 태그(v0.1.0 등)는 세지 않는다. 정식 버전은 v1.0.0부터 시작한다
latest=$(git tag -l 'v*' | grep -E '^v[1-9][0-9]*\.[0-9]+\.[0-9]+$' | sed 's/^v//' \
  | sort -t. -k1,1n -k2,2n -k3,3n | tail -n 1 || true)
if [[ -z "$latest" ]]; then
  next=1.0.0
else
  IFS=. read -r major minor patch <<< "$latest"
  next="$major.$minor.$((patch + 1))"
fi

# 다시 실행해도(재시도) 같은 커밋에 버전을 또 만들지 않는다
if [[ "$mode" == main ]]; then
  pattern='^v[0-9]+\.[0-9]+\.[0-9]+$'
else
  pattern='^v[0-9]+\.[0-9]+\.[0-9]+-dev\.[0-9]+$'
fi
existing=$(git tag --points-at "$sha" | grep -E "$pattern" | head -n 1 || true)

if [[ -n "$existing" ]]; then
  version=$existing
elif [[ "$mode" == main ]]; then
  version="v$next"
else
  last=$(git tag -l "v$next-dev.*" | grep -E "^v${next//./\\.}-dev\.[0-9]+$" | sed 's/.*-dev\.//' | sort -n | tail -n 1 || true)
  version="v$next-dev.$(( ${last:-0} + 1 ))"
fi

# main과 트리가 같은 dev 사전 릴리스 (가장 최근 것). 없으면 빈 값
find_dev_pair() {
  local tree tag
  tree=$(git rev-parse "$sha^{tree}")
  for tag in $(git tag -l 'v*-dev.*' --sort=-creatordate); do
    if [[ "$(git rev-parse "$tag^{tree}")" == "$tree" ]]; then
      echo "$tag"
      return
    fi
  done
}

if [[ -n "${DRY_RUN:-}" ]]; then
  echo "$version"
  [[ "$mode" == main ]] && echo "dev pair: $(find_dev_pair)"
  exit 0
fi

image_note=''
if [[ "$mode" == main && -z "$existing" ]]; then
  # 기다리지 않는다 (2026-12-02). 짝이 아직 없으면 그냥 끝내고, 같은 코드의 dev release가 끝날 때 main release를 다시 부른다
  dev_tag=$(find_dev_pair)
  if [[ -z "$dev_tag" ]]; then
    msg="main과 코드가 같은 dev 사전 릴리스가 아직 없습니다. dev CI가 끝나면 이어서 정식 릴리스와 배포를 합니다 (dev CI가 실패했거나 main에만 있는 변경이 있으면 진행되지 않음)"
    echo "::notice::$msg"
    echo "### 정식 릴리스 대기: $msg" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
    exit 0
  fi
  dev_image=$(gh release view "$dev_tag" --json body -q .body | grep -oE '[a-z0-9./-]+@sha256:[0-9a-f]{64}' | head -n 1 || true)
  [[ -n "$dev_image" ]] || { echo "::error::$dev_tag 릴리스 본문에 DEV 이미지가 없습니다" >&2; exit 1; }
  image_note=$(printf '## DEV 검증 이미지\n- 같은 코드로 DEV에서 돌던 버전: [%s](https://github.com/%s/releases/tag/%s)\n- 이미지: `%s`\n- prod를 켜면 다시 빌드하지 않고 이 이미지를 승격한다\n\n' \
    "$dev_tag" "${GITHUB_REPOSITORY:?}" "$dev_tag" "$dev_image")
fi
if [[ "$mode" == dev ]]; then
  result=verified-image/image-result.txt
  repository=$(awk -F= '$1 == "image.repository" {print $2}' "$result")
  digest=$(awk -F= '$1 == "image.digest" {print $2}' "$result")
  sha_tag=$(awk -F= '$1 == "image.tag" {print $2}' "$result")
  [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ && "$repository" == "${TARGET_IMAGE:?}" ]] \
    || { echo "::error::Unexpected DEV image evidence" >&2; exit 1; }
  image_note=$(printf '## DEV 이미지\n- `%s@%s`\n- 태그: `%s`, `%s`\n\n' "$repository" "$digest" "$version" "$sha_tag")
fi

if [[ -z "$existing" ]]; then
  if [[ "$mode" == main ]]; then
    gh release create "$version" --target "$sha" --title "$version" --latest \
      --generate-notes --notes "$image_note"
  else
    gh release create "$version" --target "$sha" --title "$version" --prerelease --latest=false \
      --generate-notes --notes "$image_note"
  fi
  echo "Released $version at $sha"
else
  echo "Already released $version at $sha"
fi
# main은 이 버전으로 서버 배포 PR을 만든다 (2026-12-02, SCRUM-476: 정식 릴리스 때만 배포)
if [[ "$mode" == main ]]; then
  echo "version=$version" >> "${GITHUB_OUTPUT:-/dev/null}"
fi

# DEV ECR 이미지에 버전 태그를 더한다. 같은 태그가 이미 그 이미지에 있으면 넘어간다 (태그는 IMMUTABLE)
if [[ "$mode" == dev ]]; then
  name=${repository#*/}
  manifest=$(aws ecr batch-get-image --repository-name "$name" --image-ids imageDigest="$digest" \
    --query 'images[0].imageManifest' --output text)
  media_type=$(aws ecr batch-get-image --repository-name "$name" --image-ids imageDigest="$digest" \
    --query 'images[0].imageManifestMediaType' --output text)
  # 다시 실행하면 같은 이미지에 같은 태그가 이미 있다 (ImageAlreadyExists, 성공으로 본다).
  # 다른 이미지에 같은 태그가 있으면(ImageTagAlreadyExists) 실패한다. 배포 역할에 DescribeImages가 없어 미리 묻지 않는다
  if put_error=$(aws ecr put-image --repository-name "$name" --image-tag "$version" \
      --image-manifest "$manifest" --image-manifest-media-type "$media_type" 2>&1 > /dev/null); then
    echo "ECR tagged $repository:$version -> $digest"
  elif [[ "$put_error" == *ImageAlreadyExistsException* ]]; then
    echo "ECR already tagged $version"
  else
    echo "$put_error" >&2
    exit 1
  fi
  {
    echo "### $version"
    echo "- 이미지: \`$repository@$digest\`"
  } >> "${GITHUB_STEP_SUMMARY:-/dev/null}"

  # main이 이미 이 코드인데 정식 릴리스가 없으면(main이 먼저 머지되어 짝 없이 끝난 경우) main release를 다시 부른다
  # main을 못 받아오면(브랜치가 없는 등) 넘어간다
  if git fetch --quiet --force origin main 2>/dev/null; then
    main_sha=$(git rev-parse origin/main)
    if [[ "$(git rev-parse "$main_sha^{tree}")" == "$(git rev-parse "$sha^{tree}")" ]] \
        && ! git tag --points-at "$main_sha" | grep -qE '^v[0-9]+\.[0-9]+\.[0-9]+$'; then
      workflow=${GITHUB_WORKFLOW_REF:?}
      workflow=${workflow%@*}
      gh workflow run "${workflow##*/}" --ref main
      echo "main release 다시 실행: ${workflow##*/} (main $main_sha)"
    fi
  fi
fi
