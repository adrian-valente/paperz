#!/bin/sh
# Leak check for paperz (docs/open-source-audit.md, "Leak checks"). Run by pre-commit and CI.
#
# Fails (exit 1) when a tracked file:
#   env-file      is a .env file other than .env.example;
#   env-example   is .env.example and assigns a value that is neither empty nor a <placeholder>;
#   env-secret    sets a PAPERZ_*KEY/SECRET/PASSWORD/TOKEN variable (or its ${VAR:-default}) to a
#                 literal value other than the dev database default "paperz";
#   private-key   contains a PEM private key block;
#   token-*       contains a provider token format: OpenAI/Anthropic-style sk-..., GitHub, Slack,
#                 AWS, Google, a JWT, or a paperz personal API token (pz_...);
#   api-key-literal  assigns a long literal to an api-key / x-api-key / secret-key style name;
#   db-password   contains a URL with a password other than the dev default "paperz";
#   email         contains an email address outside the reserved example domains
#                 (example.com/.org/.net, *.example, *.test, *.invalid, *.localhost).
#
# Fake secrets in tests must contain "not-a-real" (e.g. "sk-test-not-a-real-key") or stay short.
# Anything else that is a known false positive goes in .leaks-allowlist (format in that file).
# Secrets are never printed in full: only their first 4 characters.
#
# Usage: sh scripts/check_leaks.sh [--untracked]
#   --untracked  also scan untracked files that are not git-ignored (before `git add`).
# Exit status: 0 clean, 1 findings, 2 usage or environment error. Needs only sh, git, sed, awk.

set -u

root=$(git rev-parse --show-toplevel 2>/dev/null) || {
	echo "check_leaks: not inside a git work tree" >&2
	exit 2
}
cd "$root" || exit 2

untracked=""
case "${1:-}" in
"") ;;
--untracked) untracked="--untracked" ;;
*)
	echo "usage: sh scripts/check_leaks.sh [--untracked]" >&2
	exit 2
	;;
esac

ALLOWLIST=.leaks-allowlist
TAB=$(printf '\t')
tmp=$(mktemp -d 2>/dev/null || mktemp -d -t check_leaks) || exit 2
trap 'rm -rf "$tmp"' EXIT
trap 'exit 2' HUP INT TERM
: >"$tmp/raw"

list_files() {
	if [ -n "$untracked" ]; then
		git ls-files --cached --others --exclude-standard
	else
		git ls-files
	fi
}

# scan CHECK PATTERN [git grep options]: append "CHECK<TAB>FILE<TAB>LINE<TAB>MATCH" per match.
scan() {
	check=$1
	pattern=$2
	shift 2
	git grep $untracked -nIoE "$@" -e "$pattern" -- . ":(exclude)$ALLOWLIST" |
		sed -n "s/^\([^:]*\):\([0-9][0-9]*\):\(.*\)\$/$check$TAB\1$TAB\2$TAB\3/p" >>"$tmp/raw"
}

# --- .env files -----------------------------------------------------------------------------------
list_files | grep -E '(^|/)(\.env(\.[^/]*)?|[^/]+\.env)$' | grep -vE '(^|/)\.env\.example$' |
	sed "s/^/env-file$TAB/; s/\$/${TAB}1${TAB}tracked .env file/" >>"$tmp/raw"

if [ -f .env.example ]; then
	awk -v tab="$TAB" '
		/^[[:space:]]*(#|$)/ { next }
		{
			line = $0
			sub(/^[[:space:]]*(export[[:space:]]+)?/, "", line)
			eq = index(line, "=")
			if (eq == 0) next
			value = substr(line, eq + 1)
			sub(/[[:space:]]+#.*$/, "", value)
			gsub(/^[[:space:]"\047]+|[[:space:]"\047]+$/, "", value)
			if (value == "" || value ~ /^<[^>]*>$/) next
			print "env-example" tab ".env.example" tab NR tab value
		}' .env.example >>"$tmp/raw"
fi

# --- secrets --------------------------------------------------------------------------------------
B='(^|[^A-Za-z0-9_])'
scan env-secret "PAPERZ_[A-Z0-9_]*(KEY|SECRET|PASSWORD|PASSWD|TOKEN)[A-Z0-9_]*[\"']?[[:space:]]*[=:][[:space:]]*[\"']?[^[:space:]\"'\$<{}]{4,}"
scan private-key '-----BEGIN ([A-Z0-9]+ )*PRIVATE KEY( BLOCK)?-----'
scan token-sk "${B}sk-[A-Za-z0-9_-]{32,}"
scan token-github "${B}(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})"
scan token-slack "${B}xox[abposr]-[A-Za-z0-9-]{10,}"
scan token-aws "${B}(AKIA|ASIA)[A-Z0-9]{16}"
scan token-google "${B}AIza[A-Za-z0-9_-]{35}"
scan token-jwt "${B}eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
scan token-paperz "${B}pz_[A-Za-z0-9_-]{40,}"
scan api-key-literal "(x-api-key|api[_-]?key|apikey|secret[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret)[\"']?[[:space:]]*[=:,][[:space:]]*[\"'][A-Za-z0-9_-]{32,}[\"']" -i
scan db-password "[A-Za-z][A-Za-z0-9+.-]*://[^:/[:space:]\"'@]+:[^@/[:space:]\"']+@"

# --- personal and company email addresses ---------------------------------------------------------
scan email '[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'

# --- filter (built-in placeholders, .leaks-allowlist) and report ----------------------------------
[ -f "$ALLOWLIST" ] || ALLOWLIST=/dev/null
awk -v allow="$ALLOWLIST" '
	BEGIN {
		FS = "\t"
		while ((getline l < allow) > 0) {
			if (l ~ /^[[:space:]]*(#|$)/) continue
			sub(/[[:space:]]+$/, "", l)
			pats[++np] = l
		}
	}
	function mask(s) { return substr(s, 1, 4) "..." }
	{
		check = $1; file = $2; line = $3; m = $4
		for (i = 5; i <= NF; i++) m = m "\t" $i
		if (check ~ /^token-/ && substr(m, 1, 1) !~ /[A-Za-z0-9-]/) m = substr(m, 2)
		value = m
		if (check == "env-secret" || check == "api-key-literal") {
			value = m
			sub(/^[^=:,]*[=:,][[:space:]]*/, "", value)
			gsub(/["\047]/, "", value)
			if (check == "env-secret") sub(/^[-=?]/, "", value) # ${PAPERZ_X:-default}
			if (tolower(value) ~ /not-a-real|changeme|placeholder/ || value == "paperz") next
		}
		if (check == "token-sk" && !(m ~ /[A-Z]/ && m ~ /[0-9]/)) next
		if (check == "db-password") {
			value = m
			sub(/^.*:\/\/[^:]*:/, "", value)
			sub(/@$/, "", value)
			if (value == "paperz" || value ~ /^[$<{*]/) next
		}
		if (check == "email") {
			domain = tolower(m)
			sub(/^.*@/, "", domain)
			if (domain ~ /^example\.(com|org|net)$/ || domain ~ /\.(example|test|invalid|localhost)$/) next
		}
		key = check ":" file ":" m
		for (i = 1; i <= np; i++) if (key ~ pats[i]) next
		if (check == "email" || check == "env-file") shown = m
		else if (check == "env-secret") { name = m; sub(/["\047]?[[:space:]]*[=:].*$/, "", name); shown = name " = " mask(value) }
		else shown = mask(value)
		printf "%s:%s: %s: %s\n", file, line, check, shown
		n++
	}
	END { exit n > 0 ? 1 : 0 }
' "$tmp/raw" >"$tmp/report"
status=$?

files=$(list_files | wc -l | tr -d ' ')
if [ "$status" -eq 0 ]; then
	echo "check_leaks: OK ($files files scanned)"
	exit 0
fi
cat "$tmp/report"
echo "check_leaks: $(wc -l <"$tmp/report" | tr -d ' ') finding(s) in $files files scanned." >&2
echo "Remove the value (secrets belong in .env), use a placeholder (\"not-a-real\" in tests," >&2
echo "example.org addresses), or add a commented entry to .leaks-allowlist." >&2
exit 1
