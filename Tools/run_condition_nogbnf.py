"""GBNF 미적용 대조 측정용 요청 클라이언트.

run_condition.py(본측정 클라이언트)를 수정하지 않고 그대로 불러 쓴다. 바뀌는 것은 두 가지뿐이다.
1. 요청을 보내기 직전에 UE가 만든 payload에서 "grammar" 필드만 제거한다.
   프롬프트, temperature, max_tokens, repeat_penalty, seed, 재시도·대체 대사 규칙은 그대로다.
2. 응답을 JSON으로 해석하지 않고, 생성된 문장 전체를 대사로 보고 코드로 검사한다.
   검사 규칙은 본측정 GBNF의 string 규칙과 같다: [가-힣ㄱ-ㅎㅏ-ㅣ,.!?~· ]{10,120}
   의뢰 유형·품목·수량은 게임(케이스)이 정하므로 모델 출력에서 검사하지 않는다.

run_matrix.py --output-constraint none 으로 실행한다. 직접 실행할 때의 인자는 run_condition.py와 같다.
"""
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import run_condition as base  # noqa: E402

OUTPUT_CONSTRAINT = "none_postcheck"
ALLOWED_TEXT = re.compile(r"[가-힣ㄱ-ㅎㅏ-ㅣ,.!?~· ]{10,120}")
QUOTE_PAIRS = [('"', '"'), ("“", "”"), ("'", "'"), ("‘", "’"), ("「", "」"), ("『", "』")]
POSTCHECK_RULE = dict(
    output_constraint=OUTPUT_CONSTRAINT,
    grammar_removed_from_payload=True,
    normalization="앞뒤 공백 제거 후, 문장 전체를 감싼 따옴표 한 쌍만 제거",
    allowed_pattern=ALLOWED_TEXT.pattern,
    pattern_source="본측정 GBNF string 규칙과 동일",
    quest_fields="게임 케이스 값 사용(모델 출력에서 검사하지 않음)",
    failure_errors=["Truncated", "UnexpectedFinishReason", "EmptyDialogue", "PostCheckLength", "PostCheckInvalidCharacters"],
)


def normalize(content):
    text = (content or "").strip()
    for left, right in QUOTE_PAIRS:
        if len(text) >= len(left) + len(right) and text.startswith(left) and text.endswith(right):
            text = text[len(left):len(text) - len(right)].strip()
            break
    return text


def validate_plain(content, case, finish):
    if finish != "stop":
        raise ValueError("Truncated" if finish == "length" else "UnexpectedFinishReason")
    text = normalize(content)
    if not text:
        raise ValueError("EmptyDialogue")
    if not 10 <= len(text) <= 120:
        raise ValueError("PostCheckLength")
    if not ALLOWED_TEXT.fullmatch(text):
        raise ValueError("PostCheckInvalidCharacters")
    return text


_original_attempt = base.attempt


def attempt_without_grammar(url, payload, timeout):
    # 같은 dict를 수정하므로 원자료로 저장되는 raw_request에도 grammar가 남지 않는다.
    payload.pop("grammar", None)
    return _original_attempt(url, payload, timeout)


def output_directory(argv):
    for index, value in enumerate(argv):
        if value == "--output-directory" and index + 1 < len(argv):
            return pathlib.Path(argv[index + 1])
        if value.startswith("--output-directory="):
            return pathlib.Path(value.split("=", 1)[1])
    return None


def annotate_manifest(directory):
    if directory is None:
        return
    path = directory / "manifest.json"
    if not path.is_file():
        return
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["request_client"] = "run_condition_nogbnf.py (run_condition.py + grammar 제거 + 생성 후 코드 검사)"
    manifest["output_constraint"] = OUTPUT_CONSTRAINT
    manifest["postcheck_rule"] = POSTCHECK_RULE
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    base.attempt = attempt_without_grammar
    base.validate = validate_plain
    try:
        base.main()
    finally:
        annotate_manifest(output_directory(sys.argv[1:]))


if __name__ == "__main__":
    main()
