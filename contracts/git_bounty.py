# { "Depends": "py-genlayer:1jb45aa8ynh2a9c9xn3b7qqh8sm5q93hwfp7jqmwsfhh8jpz09h6" }
from dataclasses import dataclass
import json
from genlayer import *


@allow_storage
@dataclass
class Bounty:
    bounty_id: str
    creator: str
    repo: str
    issue_url: str
    criteria: str
    reward_wei: u256
    status: str
    winner: str
    pr_url: str
    verdict_summary: str


def _fail(msg: str) -> None:
    raise gl.vm.UserError(msg)


def _extract_json(raw: str) -> dict:
    text = raw.strip()
    if "```" in text:
        parts = text.split("```")
        for part in parts:
            cleaned = part.strip()
            if cleaned.startswith("json"):
                cleaned = cleaned[4:].strip()
            if cleaned.startswith("{") and cleaned.endswith("}"):
                text = cleaned
                break
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        text = text[start : end + 1]
    return json.loads(text)


class GitBounty(gl.Contract):
    bounties: TreeMap[str, Bounty]
    claimable: TreeMap[str, u256]
    total_bounties: u256
    total_verified: u256
    total_paid_wei: u256

    def __init__(self):
        self.total_bounties = u256(0)
        self.total_verified = u256(0)
        self.total_paid_wei = u256(0)

    @gl.public.write.payable
    def create_bounty(
        self,
        bounty_id: str,
        repo: str,
        issue_url: str,
        criteria: str,
    ) -> dict:
        bid = bounty_id.strip()
        if len(bid) < 2 or len(bid) > 64:
            _fail("bounty_id must be 2-64 characters")
        if bid in self.bounties:
            _fail("bounty_id already exists")

        clean_repo = repo.strip().strip("/")
        if "/" not in clean_repo or len(clean_repo) < 3:
            _fail("repo must be in owner/name format")

        clean_issue = issue_url.strip()
        if not clean_issue.startswith("https://github.com/"):
            _fail("issue_url must start with https://github.com/")

        clean_criteria = criteria.strip()
        if len(clean_criteria) < 10:
            _fail("criteria must be at least 10 characters")

        reward = gl.message.value
        creator = str(gl.message.sender_address)

        self.bounties[bid] = Bounty(
            bounty_id=bid,
            creator=creator,
            repo=clean_repo,
            issue_url=clean_issue,
            criteria=clean_criteria,
            reward_wei=reward,
            status="OPEN",
            winner="",
            pr_url="",
            verdict_summary="",
        )
        self.total_bounties = self.total_bounties + u256(1)
        return {"bounty_id": bid, "status": "OPEN", "reward_wei": str(reward)}

    @gl.public.write
    def verify_pr(self, bounty_id: str, pr_number: int, contributor: str) -> dict:
        bid = bounty_id.strip()
        if bid not in self.bounties:
            _fail("Bounty not found")

        b = self.bounties[bid]
        if b.status != "OPEN":
            _fail(f"Bounty is not OPEN (current: {b.status})")
        if pr_number <= 0:
            _fail("pr_number must be positive")

        winner_addr = contributor.strip()
        if len(winner_addr) < 10:
            _fail("Invalid contributor address")

        api_url = f"https://api.github.com/repos/{b.repo}/pulls/{pr_number}"
        pr_html_url = f"https://github.com/{b.repo}/pull/{pr_number}"
        criteria_text = b.criteria

        def fetch_pr_summary() -> str:
            resp = gl.nondet.web.get(api_url)
            body = resp.body.decode("utf-8", errors="replace")
            data = json.loads(body)
            trimmed = {
                "number": data.get("number"),
                "state": data.get("state"),
                "merged": data.get("merged"),
                "title": data.get("title"),
                "user": (data.get("user") or {}).get("login"),
                "body": (data.get("body") or "")[:3000],
                "changed_files": data.get("changed_files"),
                "additions": data.get("additions"),
                "deletions": data.get("deletions"),
            }
            return json.dumps(trimmed)

        verdict_raw = gl.eq_principle.prompt_non_comparative(
            fetch_pr_summary,
            task=(
                f"Evaluate whether this GitHub Pull Request satisfies the bounty criteria: '{criteria_text}'. "
                "Return ONLY valid JSON with keys: "
                "{\"approved\": true or false, \"reason\": \"short 1-2 sentence explanation\"}."
            ),
            criteria=(
                "1. Output must be valid JSON with boolean 'approved' and string 'reason'. "
                "2. Approve ONLY if the PR is merged (merged == true) OR clearly resolves the stated criteria. "
                "3. Do not invent facts outside the provided PR JSON."
            ),
        )

        parsed = _extract_json(verdict_raw)
        approved = bool(parsed.get("approved", False))
        reason = str(parsed.get("reason", "No reason provided"))[:400]

        if approved:
            b.status = "APPROVED"
            b.winner = winner_addr
            b.pr_url = pr_html_url
            b.verdict_summary = reason
            self.bounties[bid] = b

            prev = self.claimable.get(winner_addr, u256(0))
            self.claimable[winner_addr] = prev + b.reward_wei
            self.total_verified = self.total_verified + u256(1)
            self.total_paid_wei = self.total_paid_wei + b.reward_wei
        else:
            b.pr_url = pr_html_url
            b.verdict_summary = f"Rejected PR #{pr_number}: {reason}"
            self.bounties[bid] = b

        return {
            "bounty_id": bid,
            "approved": approved,
            "status": b.status,
            "pr_url": pr_html_url,
            "reason": reason,
        }

    @gl.public.write
    def cancel_bounty(self, bounty_id: str) -> dict:
        bid = bounty_id.strip()
        if bid not in self.bounties:
            _fail("Bounty not found")
        b = self.bounties[bid]
        sender = str(gl.message.sender_address)
        if sender != b.creator:
            _fail("Only bounty creator can cancel")
        if b.status != "OPEN":
            _fail("Only OPEN bounties can be cancelled")

        b.status = "CANCELLED"
        self.bounties[bid] = b
        prev = self.claimable.get(sender, u256(0))
        self.claimable[sender] = prev + b.reward_wei
        return {"bounty_id": bid, "status": "CANCELLED", "refunded_wei": str(b.reward_wei)}

    @gl.public.write
    def withdraw(self) -> dict:
        sender = str(gl.message.sender_address)
        amount = self.claimable.get(sender, u256(0))
        if amount == u256(0):
            _fail("No claimable balance")
        self.claimable[sender] = u256(0)
        return {"account": sender, "withdrawn_wei": str(amount)}

    @gl.public.view
    def get_bounty(self, bounty_id: str) -> dict:
        bid = bounty_id.strip()
        if bid not in self.bounties:
            return {"found": False, "bounty_id": bid}
        b = self.bounties[bid]
        return {
            "found": True,
            "bounty_id": b.bounty_id,
            "creator": b.creator,
            "repo": b.repo,
            "issue_url": b.issue_url,
            "criteria": b.criteria,
            "reward_wei": str(b.reward_wei),
            "status": b.status,
            "winner": b.winner,
            "pr_url": b.pr_url,
            "verdict_summary": b.verdict_summary,
        }

    @gl.public.view
    def get_claimable(self, account: str) -> str:
        return str(self.claimable.get(account.strip(), u256(0)))

    @gl.public.view
    def get_stats(self) -> dict:
        return {
            "total_bounties": str(self.total_bounties),
            "total_verified": str(self.total_verified),
            "total_paid_wei": str(self.total_paid_wei),
        }