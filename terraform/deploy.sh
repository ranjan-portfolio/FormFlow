#!/usr/bin/env bash
# Creates the modules parent first and deletes them child first.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
ENVIRONMENT="${ENVIRONMENT:-poc}"
SETTINGS="$ROOT/environments/$ENVIRONMENT"
BUILD="$ROOT/.build/$ENVIRONMENT"

# module: its parents. A module comes after all its parents. It gets their outputs as inputs.
ORDER="
state-bucket:
vpc:
subnets: vpc
route-tables: vpc subnets
internet-gateway: vpc route-tables
eip: internet-gateway
nat-gateway: subnets route-tables internet-gateway eip
vpc-endpoints: vpc route-tables
security-groups: vpc
dynamodb:
ecr:
secrets:
logs:
iam: dynamodb ecr secrets logs
ecs-cluster:
mock-api: subnets nat-gateway vpc-endpoints security-groups ecr logs iam ecs-cluster
worker: subnets nat-gateway vpc-endpoints security-groups dynamodb secrets ecr logs iam ecs-cluster mock-api
dns-zone:
certificate: dns-zone
load-balancer: vpc subnets internet-gateway security-groups dns-zone certificate
console: subnets nat-gateway vpc-endpoints security-groups dynamodb ecr logs iam ecs-cluster load-balancer
"

usage() {
  cat <<'TEXT'
Usage: ./deploy.sh COMMAND [--only MODULE | --to MODULE] [--yes]

  up        Create or update the modules, parents first
  down      Delete them, children first. The state bucket stays
  plan      Show what up would change
  status    List the modules, their parents and how many resources each has
  output    Show a module's outputs (needs --only)
  image     Build FormFlow and push it. Then run up to use it
  secrets   Copy the worker's credentials from .env to Secrets Manager
  check     Validate every module. Needs no AWS account

  --only MODULE   Just this one
  --to MODULE     Everything up to and including this one
  --yes           Do not ask before each change

ENVIRONMENT=name uses environments/name instead of environments/poc.
TEXT
}

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
die() { printf '\nStopped: %s\n' "$*" >&2; exit 1; }

modules() { printf '%s' "$ORDER" | sed -n 's/^\([a-z0-9-]*\):.*/\1/p'; }
parents() { printf '%s' "$ORDER" | sed -n "s/^$1: *//p"; }
children() { printf '%s' "$ORDER" | awk -v m="$1" '{ for (i = 2; i <= NF; i++) if ($i == m) print substr($1, 1, length($1) - 1) }'; }

confirm() {
  [ "$YES" = 1 ] && return
  local answer
  read -r -p "$1 Type $2 to continue: " answer
  [ "$answer" = "$2" ] || die "nothing was changed."
}

# AWS -------------------------------------------------------------------------
connect() {
  ACCOUNT="$(aws sts get-caller-identity --query Account --output text)" ||
    die "AWS sign-in failed. Sign in with the AWS CLI, or set AWS_PROFILE."
  [ -z "$ACCOUNT_ID" ] || [ "$ACCOUNT_ID" = "$ACCOUNT" ] ||
    die "you are signed in to account $ACCOUNT, but settings.sh allows only $ACCOUNT_ID."
  STATE_BUCKET="$NAME-tfstate-$ACCOUNT"
  printf 'AWS account %s, region %s, environment %s\n' "$ACCOUNT" "$REGION" "$ENVIRONMENT"
}

bucket_exists() { aws s3api head-bucket --bucket "$STATE_BUCKET" >/dev/null 2>&1; }

# Reads every state file once, so that a failed read is never mistaken for "does not exist".
load_states() {
  rm -rf "$BUILD/states" && mkdir -p "$BUILD/states"
  bucket_exists || return 0
  aws s3 sync "s3://$STATE_BUCKET/$ENVIRONMENT/" "$BUILD/states" --exclude '*' --include '*.tfstate' --only-show-errors ||
    die "could not read the state files."
}
load_state() { aws s3 cp "s3://$STATE_BUCKET/$ENVIRONMENT/$1.tfstate" "$BUILD/states/$1.tfstate" --only-show-errors; }

count() {
  local file="$BUILD/states/$1.tfstate"
  if [ "$1" = state-bucket ]; then
    if bucket_exists; then echo 1; else echo 0; fi
  elif [ -f "$file" ]; then
    jq '[.resources[] | select(.mode == "managed") | .instances[]] | length' "$file"
  else
    echo 0
  fi
}
exists() { [ "$(count "$1")" -gt 0 ]; }
outputs() { jq '.outputs | map_values(.value)' "$BUILD/states/$1.tfstate"; }

# Terraform -------------------------------------------------------------------
tf() {
  local module="$1"
  shift
  TF_DATA_DIR="$BUILD/$module" terraform -chdir="$ROOT/modules/$module" "$@"
}

# Each module has its own state file: ENVIRONMENT/MODULE.tfstate in the state bucket.
init() {
  if [ "$1" = state-bucket ]; then
    tf "$1" init -input=false -reconfigure -backend-config="path=$SETTINGS/state-bucket.tfstate" >"$BUILD/init.log" 2>&1
  else
    tf "$1" init -input=false -reconfigure -backend-config="bucket=$STATE_BUCKET" \
      -backend-config="key=$ENVIRONMENT/$1.tfstate" -backend-config="region=$REGION" \
      -backend-config="encrypt=true" -backend-config="use_lockfile=true" >"$BUILD/init.log" 2>&1
  fi || { cat "$BUILD/init.log" >&2; die "terraform init failed for $1."; }
}

# A module's inputs are its parents' outputs with the same name, plus a few values from this script.
# Prepares ARGS for terraform.
inputs() {
  local module="$1" image="${2:-unused}" parent
  local declared
  declared="$(sed -n 's/^variable "\(.*\)".*/\1/p' "$ROOT/modules/$module/variables.tf" | jq -R . | jq -s .)"
  {
    jq -n --arg name "$NAME" --arg region "$REGION" --arg bucket "$STATE_BUCKET" --arg image "$image" \
      --arg keys "$SECRET_KEYS" \
      '{name: $name, region: $region, state_bucket: $bucket, image: $image, secret_keys: ($keys | split(" "))}'
    for parent in $(parents "$module"); do outputs "$parent"; done
  } | jq -s --argjson declared "$declared" \
    'add | with_entries(select(.key as $key | $declared | index($key)))' >"$BUILD/$module.inputs.json"
  ARGS=(-input=false -var-file="$BUILD/$module.inputs.json")
  if [ -f "$SETTINGS/$module.tfvars" ]; then ARGS+=(-var-file="$SETTINGS/$module.tfvars"); fi
}

# Checks before a module is created ---------------------------------------------
newest_image() {
  local repository url tag
  repository="$(outputs ecr | jq -r .repository_name)"
  url="$(outputs ecr | jq -r .repository_url)"
  tag="$(aws ecr describe-images --region "$REGION" --repository-name "$repository" --filter tagStatus=TAGGED \
    --query 'sort_by(imageDetails, &imagePushedAt)[-1].imageTags[0]' --output text)"
  if [ "$tag" != None ] && [ -n "$tag" ]; then echo "$url:$tag"; fi
}

push_image() {
  exists ecr || die "create the repository first: ./deploy.sh up --only ecr"
  local url image
  url="$(outputs ecr | jq -r .repository_url)"
  image="$url:$(date -u +%Y%m%d-%H%M%S)"
  say "Building $image"
  docker build --platform linux/arm64 --provenance=false -t "$image" "$ROOT/.."
  aws ecr get-login-password --region "$REGION" | docker login --username AWS --password-stdin "${url%%/*}"
  docker push "$image"
}

check_secrets() {
  local arn found key
  arn="$(outputs secrets | jq -r .worker_secret_arn)"
  # Only the names of the values are kept.
  found="$(aws secretsmanager get-secret-value --region "$REGION" --secret-id "$arn" --query SecretString --output text 2>/dev/null |
    jq -r 'keys[]')" || found=""
  for key in $SECRET_KEYS; do
    printf '%s\n' "$found" | grep -qx "$key" || die "the worker's secret has no $key. Run: ./deploy.sh secrets"
  done
}

check_dns() {
  local domain wanted found
  domain="$(outputs dns-zone | jq -r .domain)"
  wanted="$(outputs dns-zone | jq -r '.name_servers[]' | sed 's/\.$//' | sort)"
  found="$(dig +short NS "$domain" | sed 's/\.$//' | sort)"
  [ "$wanted" = "$found" ] && return
  say "Where you manage the parent domain, add these NS records for $domain:"
  printf '%s\n' "$wanted"
  die "the certificate cannot be issued before that. Run the same command again once they are added."
}

prepare() {
  IMAGE=unused
  local parent
  for parent in $(parents "$1"); do exists "$parent" || die "$1 needs $parent. Create it first: ./deploy.sh up --only $parent"; done
  if [ -f "$SETTINGS/$1.tfvars" ] && grep -v '^ *#' "$SETTINGS/$1.tfvars" | grep -q CHANGE_ME; then
    die "replace CHANGE_ME in environments/$ENVIRONMENT/$1.tfvars."
  fi
  case "$1" in
    mock-api | worker | console)
      IMAGE="$(newest_image)"
      if [ -z "$IMAGE" ] && [ "$COMMAND" = up ]; then
        push_image
        IMAGE="$(newest_image)"
      fi
      ;;
    load-balancer)
      if grep -q '^allowed_cidrs *= *\[\]' "$SETTINGS/security-groups.tfvars"; then
        die "nobody could open the console. Add your address to environments/$ENVIRONMENT/security-groups.tfvars, then run ./deploy.sh up again."
      fi
      if [ -z "${TF_VAR_entra_client_secret:-}" ]; then
        read -r -s -p "Client secret of the console's Entra ID app: " TF_VAR_entra_client_secret
        echo
        [ -n "$TF_VAR_entra_client_secret" ] || die "no secret was given."
        export TF_VAR_entra_client_secret
      fi
      ;;
  esac
  if [ "$COMMAND" = up ]; then
    case "$1" in
      worker) check_secrets ;;
      certificate) check_dns ;;
    esac
  fi
}

# Commands ----------------------------------------------------------------------
selected() {
  local module
  if [ -n "$ONLY" ]; then echo "$ONLY"; return; fi
  for module in $(modules); do
    echo "$module"
    if [ "$module" = "$TO" ]; then return; fi
  done
}

up() {
  confirm "This creates or changes resources that AWS charges for." "$ENVIRONMENT"
  local module approve=()
  [ "$YES" = 1 ] && approve=(-auto-approve)
  for module in $(selected); do
    say "$module"
    if [ "$module" = state-bucket ] && bucket_exists && [ ! -f "$SETTINGS/state-bucket.tfstate" ]; then
      echo "Already created from another computer."
      continue
    fi
    prepare "$module"
    init "$module"
    inputs "$module" "$IMAGE"
    tf "$module" apply "${ARGS[@]}" ${approve[@]+"${approve[@]}"}
    if [ "$module" != state-bucket ]; then load_state "$module"; fi
  done
  say "Done."
}

plan() {
  local module parent missing
  for module in $(selected); do
    say "$module"
    missing=""
    for parent in $(parents "$module"); do exists "$parent" || missing="$missing $parent"; done
    if [ -n "$missing" ]; then echo "Cannot be planned until these exist:$missing"; continue; fi
    if [ "$module" != state-bucket ] && ! bucket_exists; then echo "Cannot be planned until the state bucket exists."; continue; fi
    prepare "$module"
    init "$module"
    inputs "$module" "$IMAGE"
    tf "$module" plan -lock=false "${ARGS[@]}"
  done
}

down() {
  [ -z "$TO" ] || die "use --only with down, or neither."
  [ "$ONLY" != state-bucket ] || die "the state bucket holds every other module's state, so it stays."
  local module child list="" found=""
  for module in $(selected); do
    if [ "$module" != state-bucket ] && exists "$module"; then list="$module $list"; found="$found $module"; fi
  done
  [ -n "$list" ] || { echo "Nothing to delete."; return; }
  if [ -n "$ONLY" ]; then
    for child in $(children "$ONLY"); do exists "$child" && die "$child still uses $ONLY. Delete $child first."; done
  fi
  echo "This permanently deletes, in this order: $list"
  case " $list" in *" dynamodb "*) echo "That includes every stored decision." ;; esac
  confirm "" "$ENVIRONMENT"
  for module in $list; do
    say "Deleting $module"
    init "$module"
    inputs "$module"
    TF_VAR_entra_client_secret=unused tf "$module" destroy "${ARGS[@]}" -auto-approve
  done
  say "Deleted. The state bucket $STATE_BUCKET stays."
}

status() {
  local module
  printf '\n%-18s %9s  %s\n' MODULE RESOURCES PARENTS
  for module in $(modules); do printf '%-18s %9s  %s\n' "$module" "$(count "$module")" "$(parents "$module")"; done
}

secrets() {
  exists secrets || die "create the secret first: ./deploy.sh up --only secrets"
  local arn
  arn="$(outputs secrets | jq -r .worker_secret_arn)"
  confirm "This copies these values from .env to Secrets Manager: $SECRET_KEYS." "$ENVIRONMENT"
  # The values go through pipes, so they never show in a command line, a file or the screen.
  local values
  values="$(cd "$ROOT/.." && uv run --quiet python terraform/read_secrets.py $SECRET_KEYS)" || die "nothing was copied."
  printf '%s' "$values" |
    aws secretsmanager put-secret-value --region "$REGION" --secret-id "$arn" --secret-string file:///dev/stdin \
      --query VersionId --output text >/dev/null
  echo "Saved."
  if exists worker; then
    aws ecs update-service --region "$REGION" --cluster "$(outputs ecs-cluster | jq -r .cluster_name)" --service worker \
      --force-new-deployment --query service.serviceName --output text >/dev/null
    echo "The worker is restarting with the new values."
  fi
}

check() {
  local module parent seen=" "
  terraform fmt -check -recursive "$ROOT" || die "run: terraform fmt -recursive"
  for module in $(modules); do
    for parent in $(parents "$module"); do
      case "$seen" in *" $parent "*) ;; *) die "$module comes before its parent $parent." ;; esac
    done
    seen="$seen$module "
    TF_DATA_DIR="$ROOT/.build/check/$module" terraform -chdir="$ROOT/modules/$module" init -backend=false -input=false >/dev/null
    TF_DATA_DIR="$ROOT/.build/check/$module" terraform -chdir="$ROOT/modules/$module" validate >/dev/null || die "$module is not valid."
    echo "$module: valid"
  done
}

COMMAND="${1:-}"
[ $# -gt 0 ] && shift
ONLY="" TO="" YES=0
while [ $# -gt 0 ]; do
  case "$1" in
    --only) ONLY="${2:-}"; shift 2 || die "--only needs a module." ;;
    --to) TO="${2:-}"; shift 2 || die "--to needs a module." ;;
    --yes) YES=1; shift ;;
    *) usage; exit 1 ;;
  esac
done
[ -z "$ONLY" ] || [ -z "$TO" ] || die "use --only or --to, not both."
for name in $ONLY $TO; do modules | grep -qx -- "$name" || die "there is no module called $name."; done

[ -f "$SETTINGS/settings.sh" ] || die "there is no environments/$ENVIRONMENT/settings.sh."
source "$SETTINGS/settings.sh"
mkdir -p "$BUILD" "$ROOT/.build/plugins"
export TF_PLUGIN_CACHE_DIR="$ROOT/.build/plugins" # One copy of the AWS provider instead of 21.
export AWS_PAGER="" AWS_REGION="$REGION"
for tool in terraform aws jq; do command -v "$tool" >/dev/null || die "install $tool first."; done

case "$COMMAND" in
  check) check ;;
  up | down | plan | status | output | image | secrets)
    connect
    load_states
    case "$COMMAND" in
      output)
        [ -n "$ONLY" ] || die "add --only MODULE."
        exists "$ONLY" || die "$ONLY has not been created."
        outputs "$ONLY"
        ;;
      image) push_image ;;
      *) "$COMMAND" ;;
    esac
    ;;
  *) usage; [ -z "$COMMAND" ] || exit 1 ;;
esac
