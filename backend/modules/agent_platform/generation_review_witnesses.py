"""把拟批准的分支还原到真实来源和步骤，核对结果沿已有 coverage_gap 链路处理。"""

import re
from collections import Counter
from copy import deepcopy

from jsonschema import Draft202012Validator

from .action_journal import action_state_hash
from .generation_evidence import quote_presentation
from .output_repair import OutputValidationError
from .test_generation_schemas import MAX_WITNESS_CLAIMS, WITNESS_CHECK_SCHEMA


_SOURCE_BOUNDARIES = re.compile(r"(?<=[。！？；!?;])|(?<=\.)(?=\s)|(?:\r?\n)[^\S\r\n]*(?:\r?\n)")
_CHECK_VALIDATOR = Draft202012Validator(WITNESS_CHECK_SCHEMA)


def _covered_branches(candidate):
    for row in candidate["source_checks"]:
        for index, branch in enumerate(row["branches"], 1):
            if branch["disposition"] in {"covered", "transition_covered", "effect_covered"}:
                evidence_id = row["evidence_id"]
                yield f"{evidence_id}/{index}", evidence_id, branch


def witness_review_input(payload, candidate, *, require_claims=True, invalid_case_ids=()):
    cases = {case["case_id"]: case for case in payload["cases"]}
    claims, cited_cases = {}, set()
    for key, evidence_id, branch in _covered_branches(candidate):
        if set(branch["case_ids"]).intersection(invalid_case_ids):
            continue
        anchors = branch.get("verification_steps", branch.get("transition_steps", []))
        claims[key] = {
            "source_ids": [evidence_id, *branch["related_evidence_ids"]],
            "rule": branch["rule"], "case_ids": branch["case_ids"], "cited_steps": anchors,
        }
        cited_cases.update(branch["case_ids"])
    if require_claims and not claims:
        raise OutputValidationError("拟批准的审查没有任何可核对的正文覆盖见证")
    return {"review_mode": "verify_witnesses", "claims": claims, "image_pages": [],
            "sources": [item for item in payload["evidence_catalog"]["items"] if item["kind"] != "image"],
            "cases": {key: {field: cases[key][field] for field in ("preconditions", "test_input", "steps")}
                      for key in sorted(cited_cases)}}


def witness_claim_subset(request, keys):
    claims = {key: request["claims"][key] for key in keys}
    cases = {case for claim in claims.values() for case in claim["case_ids"]}
    return {**request, "claims": claims, "cases": {key: request["cases"][key] for key in sorted(cases)}}


def witness_batches(request):
    """保持同源主张相邻，在已有容量内用最少批次并均衡核对数量。"""
    by_source = {}
    for key, claim in request["claims"].items():
        by_source.setdefault(claim["source_ids"][0], []).append(key)
    keys = [key for group in by_source.values() for key in group]
    if not keys:
        return
    batch_count = (len(keys) + MAX_WITNESS_CLAIMS - 1) // MAX_WITNESS_CLAIMS
    size, remainder = divmod(len(keys), batch_count)
    offset = 0
    for index in range(batch_count):
        end = offset + size + (index < remainder)
        yield witness_claim_subset(request, keys[offset:end])
        offset = end


def _witness_keys(request):
    """以核对器真正收到的来源和步骤计算身份，分支序号变化不影响同一条见证。"""
    sources = {item["evidence_id"]: action_state_hash(item) for item in request["sources"]}
    cases = {key: action_state_hash(case) for key, case in request["cases"].items()}
    return {key: action_state_hash({
        "claim": claim,
        "sources": [sources[identity] for identity in claim["source_ids"] if identity in sources],
        "cases": [cases[identity] for identity in claim["case_ids"]],
    }) for key, claim in request["claims"].items()}


def verified_witnesses(request, receipt):
    keys = _witness_keys(request)
    counts = Counter(keys.values())
    return {keys[row["claim_id"]]: deepcopy(row) for row in receipt["witness_checks"]
            if row["verified"] and not row["gaps"] and counts[keys[row["claim_id"]]] == 1}


def reuse_verified_witnesses(request, verified):
    if not verified:
        return request, []
    keys = _witness_keys(request)
    counts = Counter(keys.values())
    rows = [{**deepcopy(verified[digest]), "claim_id": key} for key, digest in keys.items()
            if digest in verified and counts[digest] == 1]
    if not rows:
        return request, []
    reused = {row["claim_id"]: request["claims"][row["claim_id"]] for row in rows}
    if witness_gaps({**request, "claims": reused}, {"witness_checks": rows}):
        raise OutputValidationError("只能复用通过来源与步骤核对的见证")
    return {**request, "claims": {key: claim for key, claim in request["claims"].items() if key not in reused}}, rows


def witness_source_scope(payload):
    """来源、人工口径及验收范围发生变化时，整组旧见证须重新判断适用性。"""
    return action_state_hash({field: payload[field] for field in (
        "source_ref", "goal", "coverage_plan", "evidence_catalog", "image_pages",
    )})


def verified_branch_references(payload, previous):
    if not previous or previous.get("witness_source_scope") != witness_source_scope(payload):
        return {}, {}
    verified = previous.get("verified_witnesses") or {}
    if not verified:
        return {}, {}
    old_versions = previous["snapshot"]["case_versions"]
    unchanged = {case["case_id"] for case in payload["cases"]
                 if case["version"] == old_versions.get(case["case_id"])}
    changed = set(old_versions) - unchanged
    previous_output = previous["raw_result"]
    request = witness_review_input(payload, previous_output, require_claims=False, invalid_case_ids=changed)
    _, reused = reuse_verified_witnesses(request, verified)
    available = {row["claim_id"] for row in reused}
    keys = _witness_keys(request)
    return ({
        key: {"evidence_id": evidence_id, "branch": branch}
        for key, evidence_id, branch in _covered_branches(previous_output) if key in available
    }, {keys[key]: verified[keys[key]] for key in available})


def expand_verified_branches(output, references):
    """短引用只能复制当前确实获准复用的原分支，模型不能在引用上改写规则或步骤。"""
    if not references or "source_checks" not in output:
        return output
    used, rows = set(), []
    for row in output["source_checks"]:
        branches = []
        for branch in row["branches"]:
            if "verified_branch_id" in branch:
                key = branch["verified_branch_id"]
                saved = references.get(key) if isinstance(key, str) else None
                if (set(branch) != {"verified_branch_id"} or saved is None or key in used
                        or saved["evidence_id"] != row["evidence_id"]):
                    raise OutputValidationError("复审引用只能使用本来源可复用的见证编号一次",
                                                details={"verified_branch_id": key})
                used.add(key)
                branch = deepcopy(saved["branch"])
            branches.append(branch)
        rows.append({**row, "branches": branches})
    return {**output, "source_checks": rows}


def witness_model_input(batch):
    """给本批实际引用的原文分配片段编号；原句不重复发送，也不要求模型计算字符偏移。"""
    source_ids = {identity for claim in batch["claims"].values() for identity in claim["source_ids"]}
    sources, fragments = [], {}
    for item in batch["sources"]:
        evidence_id = item["evidence_id"]
        if evidence_id not in source_ids:
            continue
        sources.append({key: value for key, value in item.items() if key not in {"text", "resolution"}})
        text = item.get("resolution") or item.get("text", "")
        # 单换行可能只是 PDF 折行；保留句中软换行，按句界和段界切分连续原文。
        pieces = (piece.strip() for piece in _SOURCE_BOUNDARIES.split(text))
        for index, piece in enumerate(filter(None, pieces), 1):
            fragments[f"{evidence_id}#{index}"] = {"evidence_id": evidence_id, "text": piece}
    return {**batch, "sources": sources, "source_fragments": fragments}


def _step_problem(item, claim, cases):
    case = item["case_id"]
    action, expected = item["action_step"], item["expected_step"]
    if (case not in claim["case_ids"] or type(action) is not int or type(expected) is not int
            or not 1 <= action <= expected <= len(cases[case]["steps"])):
        return "操作与随后断言须来自同一见证用例的真实步骤"
    if claim["cited_steps"] and {"case_id": case, "step_number": expected} not in claim["cited_steps"]:
        return "结果步骤须属于原审引用的位置"
    return None


def _schema_problem(error):
    problem = {"path": list(error.absolute_path), "rule": error.validator}
    if error.validator == "required":
        problem["missing_fields"] = [name for name in error.validator_value if name not in error.instance]
    elif error.validator == "additionalProperties":
        problem["unexpected_fields"] = sorted(set(error.instance) - set(error.schema["properties"]))
    elif error.validator in {"type", "minimum", "minLength"}:
        problem["expected"] = error.validator_value
    return problem


class WitnessSubmission:
    """一个专业会话内保留已通过分支，只有齐备的完整回执可以离开会话。"""

    def __init__(self, model_input):
        self._claims = model_input["claims"]
        self._cases = model_input["cases"]
        self._fragments = model_input["source_fragments"]
        self._accepted = {}

    def _row_problems(self, row, claim):
        problems = []
        for error in _CHECK_VALIDATOR.iter_errors(row):
            problem = _schema_problem(error)
            if problem not in problems:
                problems.append(problem)
        if problems:
            return problems
        if not row["verified"] and not row["gaps"]:
            return [{"message": "每个分支须给出逐项见证或明确缺口"}]
        for group in ("verified", "gaps"):
            for index, item in enumerate(row[group]):
                fragment = self._fragments.get(item["source_fragment_id"])
                if not fragment or fragment["evidence_id"] not in claim["source_ids"]:
                    problems.append({"path": [group, index, "source_fragment_id"],
                                     "message": "选择该分支所据的真实原文片段",
                                     "allowed_source_ids": claim["source_ids"]})
                explanation = "behavior" if group == "verified" else "missing"
                if not item[explanation].strip():
                    problems.append({"path": [group, index, explanation], "message": "逐项说明实际见证的行为或缺口"})
                if group == "verified" and (message := _step_problem(item, claim, self._cases)):
                    problems.append({"path": [group, index], "message": message})
        return problems

    def assemble(self, candidate):
        pending = [key for key in self._claims if key not in self._accepted]
        rows = candidate.get("witness_checks") if isinstance(candidate, dict) else None
        if not isinstance(rows, list) or set(candidate) != {"witness_checks"} or len(rows) > MAX_WITNESS_CLAIMS:
            raise OutputValidationError("步骤核对只接受 witness_checks 数组，且不能超过本批最大项数",
                details={"remaining_claim_ids": pending, "already_accepted_claim_ids": list(self._accepted)})
        ids = [row.get("claim_id") if isinstance(row, dict) else None for row in rows]
        counts = Counter(key for key in ids if isinstance(key, str) and key.strip())
        unknown = [key for key in counts if key not in self._claims]
        repeated = [key for key in counts if key in self._accepted]
        unidentified = [index for index, key in enumerate(ids) if not isinstance(key, str) or not key.strip()]
        invalid, newly_accepted = {}, {}
        for key, row in zip(ids, rows, strict=True):
            if not isinstance(key, str) or key not in self._claims or key in self._accepted:
                continue
            problems = ([{"message": "同一分支只能提交一次"}] if counts[key] > 1
                        else self._row_problems(row, self._claims[key]))
            if problems:
                invalid[key] = problems
            else:
                newly_accepted[key] = row
        missing = [key for key in pending if key not in counts]
        if not (unknown or repeated or unidentified):
            # 整个提交的分支身份合法后，锁定其中真正通过的行；拒收不会改写之前的回执。
            self._accepted.update(deepcopy(newly_accepted))
        remaining = [key for key in self._claims if key not in self._accepted]
        if remaining or unknown or repeated or unidentified:
            raise OutputValidationError("步骤核对尚未通过，请只补交 remaining_claim_ids 所列分支",
                details={"remaining_claim_ids": remaining, "invalid_claims": invalid, "missing_claim_ids": missing,
                         "unknown_claim_ids": unknown, "repeated_accepted_claim_ids": repeated,
                         "invalid_row_indexes": unidentified,
                         "already_accepted_claim_ids": [key for key in self._claims if key in self._accepted]})
        return {"witness_checks": [deepcopy(self._accepted[key]) for key in self._claims]}


def witness_receipt(model_input, completed):
    """将已校验的片段编号还原为实际原文，供现有评审结果和历史交付状态复验。"""
    fragments = model_input["source_fragments"]
    rows = []
    for row in completed["witness_checks"]:
        resolved = {"claim_id": row["claim_id"]}
        for group in ("verified", "gaps"):
            resolved[group] = []
            for item in row[group]:
                entry = dict(item)
                entry["source_quote"] = fragments[entry.pop("source_fragment_id")]["text"]
                resolved[group].append(entry)
        rows.append(resolved)
    return {"witness_checks": rows}


def witness_gaps(request, response, *, stop_on_gap=False):
    """核对原文出处、操作到断言的先后关系及结果步骤归属；同义表达由独审判断。"""
    if not isinstance(response, dict) or set(response) != {"witness_checks"}:
        raise OutputValidationError("步骤核对只能提交 witness_checks")
    sources = {item["evidence_id"]: quote_presentation(item.get("resolution") or item.get("text", ""))
               for item in request["sources"]}
    claims = request["claims"]
    gaps, seen = {}, set()
    for row in response["witness_checks"]:
        key = row["claim_id"]
        if key not in claims or key in seen:
            raise OutputValidationError("步骤核对引用未知或重复的分支", details={"claim_id": key})
        seen.add(key)
        claim = claims[key]
        if not row["verified"] and not row["gaps"]:
            raise OutputValidationError("每个分支须给出逐项见证或明确缺口", details={"claim_id": key})
        for item in [*row["verified"], *row["gaps"]]:
            quote = quote_presentation(item["source_quote"])
            if not quote or not any(quote in sources.get(identity, "") for identity in claim["source_ids"]):
                raise OutputValidationError("动作或缺口须绑定该分支所据的原文短句", details={"claim_id": key})
        for item in row["verified"]:
            if message := _step_problem(item, claim, request["cases"]):
                raise OutputValidationError(message, details={"claim_id": key})
        if row["gaps"]:
            gaps[key] = [f"「{gap['source_quote']}」{gap['missing']}" for gap in row["gaps"]]
    if seen != set(claims) and not (stop_on_gap and gaps):
        raise OutputValidationError("步骤核对遗漏拟批准分支", details={"missing_claim_ids": sorted(set(claims) - seen)})
    return gaps


def apply_witness_gaps(candidate, gaps):
    corrected = deepcopy(candidate)
    for row in corrected["source_checks"]:
        branches = []
        for index, branch in enumerate(row["branches"], 1):
            reasons = gaps.get(f"{row['evidence_id']}/{index}")
            if not reasons:
                branches.append(branch)
                continue
            for reason in dict.fromkeys(reasons):
                branches.append({"disposition": "gap", "rule": f"{branch['rule']}。步骤核对发现缺口：{reason}",
                                 "case_ids": branch["case_ids"], "related_evidence_ids": branch["related_evidence_ids"]})
        row["branches"] = branches
    return corrected
