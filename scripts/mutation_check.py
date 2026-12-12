"""뮤테이션 점검: 핵심 규칙에 일부러 결함을 심고 테스트가 실패하는지 확인한다.

테스트가 통과한다는 사실만으로는 테스트가 결함을 잡을 수 있는지 알 수 없다.
각 변형은 실행 후 반드시 원래 코드로 되돌린다. 결과는 표준 출력으로 낸다.
사용법: uv run python scripts/mutation_check.py [설명 일부 ...]
설명 일부를 주면 설명에 그 문자열이 들어간 변형만 실행한다.
"""

import os
import pathlib
import shutil
import signal
import subprocess
import sys

UV = shutil.which("uv") or "uv"
ROOT = pathlib.Path(__file__).resolve().parent.parent

GATE = "src/agentflow/domain/gate.py"
RUNNER = "src/agentflow/orchestration/runner.py"
PROGRESS = "src/agentflow/reporting/progress.py"
CHECKS = "src/agentflow/quality/checks.py"
DB = "src/agentflow/persistence/db.py"
SCHEMA = "src/agentflow/persistence/schema.py"
REPO = "src/agentflow/git/repo.py"
BASE = "src/agentflow/agents/base.py"

# (파일, 원래 코드, 변형 코드, 설명)
MUTANTS: list[tuple[str, str, str, str]] = [
    (
        GATE,
        "return finding.severity in BLOCKING_SEVERITIES or finding.violates_acceptance_criteria",
        "return False",
        "high 결함 무시",
    ),
    (GATE, "if isinstance(review, InvalidReview):", "if False:", "무효 리뷰를 통과로 처리"),
    (
        GATE,
        "    if review.commit_sha != expected_sha:\n",
        "    if False:\n",
        "스냅샷 SHA 검사 제거",
    ),
    (
        RUNNER,
        "if task.retry_count >= self._config.max_fix_retries:",
        "if task.retry_count > self._config.max_fix_retries:",
        "재시도 한도 1 초과 허용",
    ),
    (PROGRESS, '    return "fake" if any_fake else "real"', '    return "real"', "Fake 증거 포함"),
    (
        PROGRESS,
        "tenths = (numerator * 1000) // denominator",
        "tenths = round(numerator * 1000 / denominator)",
        "내림 대신 반올림",
    ),
    (
        CHECKS,
        "passed = (not timed_out) and code == 0",
        "passed = code == 0 or timed_out",
        "타임아웃을 통과로",
    ),
    (DB, '    cursor.execute("PRAGMA foreign_keys=ON")\n', "", "FK 끄기"),
    (
        RUNNER,
        "            if marker is not None:\n",
        "            if False:\n",
        "통합 중복 방지 제거",
    ),
    # 리뷰 1회차 수정 사항
    (
        RUNNER,
        "            if not self._dependencies_still_verified(task_id):\n",
        "            if False:\n",
        "통합 직전 선행 작업 재확인 제거",
    ),
    (
        SCHEMA,
        "    WHEN NEW.status != OLD.status AND NOT ({_allowed_status_pairs()})",
        "    WHEN 0",
        "전이 트리거 무력화",
    ),
    (
        PROGRESS,
        "                    Verification.commit_sha == t.verified_sha,\n",
        "",
        "현재 SHA 증거 조건 제거",
    ),
    (
        PROGRESS,
        "        any_fake = any_fake or any(rows)",
        "        any_fake = rows[-1]",
        "최신 증거만",
    ),
    # 기준선 v2 AC-03.4 (D7)
    (
        RUNNER,
        "    for dep_id in downstream_task_ids(session, task_id):",
        "    for dep_id in []:",
        "연쇄 무효화 제거",
    ),
    # M2: 격리와 스냅샷
    (
        RUNNER,
        "        return _Snap(snap.sha, violation, output_error)",
        "        return _Snap((impl and impl.commit_sha) or snap.sha, violation, output_error)",
        "에이전트가 보고한 SHA 신뢰",
    ),
    (
        RUNNER,
        "            if bad\n            else None",
        "            if False\n            else None",
        "허용 경로 검사 제거",
    ),
    (
        "src/agentflow/git/repo.py",
        "        if is_dirty(self.repo):\n",
        "        if False:\n",
        "미커밋 변경 보호 제거",
    ),
    (
        RUNNER,
        "                cwd = await self._export_async(sha)\n            except GitError",
        "                cwd = None\n            except GitError",
        "작업 worktree에서 검사",
    ),
    (
        "src/agentflow/git/repo.py",
        '_SAFE_CONFIG = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"]',
        '_SAFE_CONFIG = ["-c", "core.fsmonitor=false"]',
        "저장소 hook 실행 허용",
    ),
    (
        RUNNER,
        "is_fake = impl_result.is_fake or reviews_fake or self._config",
        "is_fake = impl_result.is_fake or self._config",
        "리뷰 Fake 여부 무시",
    ),
    # v2 리뷰 1회차 수정 사항
    (
        "src/agentflow/git/repo.py",
        '["diff", "--name-only", "--no-renames", "-z", base, sha]',
        '["diff", "--name-only", "-z", base, sha]',
        "rename 감지로 원래 경로 숨김",
    ),
    (
        SCHEMA,
        "    BEFORE UPDATE OF status ON baselines\n    WHEN NEW.status != OLD.status AND NOT (",
        "    BEFORE UPDATE OF status ON baselines\n    WHEN 0 AND NOT (",
        "기준선 상태 되돌리기 허용",
    ),
    (
        RUNNER,
        "            if not dependencies_verified(s, task_id):\n                # 선행",
        "            if False:\n                # 선행",
        "재시도 대기 중 선행 상실 무시",
    ),
    (
        RUNNER,
        "            if not dependencies_unchanged(s, ctx.task_id, dep_snapshot):",
        "            if False:",
        "기록 직전 선행 재확인 제거",
    ),
    # v2 리뷰 2회차 수정 사항
    (
        RUNNER,
        "            if not dependencies_verified(s, task_id):\n                apply_event(\n",
        "            if False:\n                apply_event(\n",
        "차단 시 선행 상실 무시",
    ),
    ("src/agentflow/git/repo.py", '"**/.gitattributes", ', "", "속성 파일 변경 허용"),
    (
        RUNNER,
        "            if user_before is not None and self._user_repo_state() != user_before:\n"
        "                # 에이전트가",
        "            if False:\n                # 에이전트가",
        "사용자 저장소 변경 무시",
    ),
    (
        "src/agentflow/persistence/db.py",
        "    if has_tables and current != expected:",
        "    if False:",
        "스키마 지문 검사 제거",
    ),
    (
        SCHEMA,
        "    WHEN NEW.baseline_id != OLD.baseline_id\n",
        "    WHEN 0\n",
        "요구사항 기준선 이동 허용",
    ),
    # v2 리뷰 3회차 수정 사항
    (
        "src/agentflow/orchestration/planning.py",
        "    if newest is not None and baseline.version <= newest:",
        "    if False:",
        "기준선 버전 역행 허용 (서비스)",
    ),
    (SCHEMA, "AND b.version >= NEW.version", "AND 0", "기준선 버전 역행 허용 (DB)"),
    (
        "src/agentflow/persistence/db.py",
        "if isinstance(fn, DDL)]",
        "if isinstance(getattr(fn, '__self__', None), DDL)]",
        "지문에서 트리거 누락",
    ),
    (
        "src/agentflow/api/app.py",
        "        actual = Path(project.requirements_path).read_bytes()",
        "        actual = Path(project.requirements_path).read_text().encode()",
        "원본 해시를 텍스트로",
    ),
    (
        RUNNER,
        ".where(Task.id == task_id, Task.status == TaskStatus.READY.value)\n",
        ".where(Task.id == task_id)\n",
        "작업 선점 재확인 제거",
    ),
    # v2 리뷰 4회차 수정 사항
    (
        SCHEMA,
        "unique=True,\n            sqlite_where=text(\"status = 'approved'\"),",
        "unique=False,\n            sqlite_where=text(\"status = 'approved'\"),",
        "승인 기준선 1개 인덱스 제거",
    ),
    (
        "src/agentflow/orchestration/projects.py",
        "    except (OSError, RuntimeError, ValueError) as exc:\n        # 없는 사용자의 홈",
        "    except ZeroDivisionError as exc:\n        # 없는 사용자의 홈",
        "경로 오류를 500으로",
    ),
    (
        RUNNER,
        "        if real and config.workspace is None and not config.allow_unisolated:",
        "        if False:",
        "격리 없는 실제 어댑터 허용",
    ),
    # K10, K14
    (
        "src/agentflow/git/repo.py",
        '_SAFE_CONFIG = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"]',
        '_SAFE_CONFIG = ["-c", "core.hooksPath=/dev/null"]',
        "fsmonitor 설정 실행 허용",
    ),
    (
        "src/agentflow/git/repo.py",
        "env = {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_VARS}",
        "env = dict(os.environ)",
        "GIT_DIR 등 환경 변수 물려받기",
    ),
    (
        RUNNER,
        "            if git_before is not None and self._integrity_changed(wt, git_before):\n"
        "                # 공유 .git",
        "            if False:\n                # 공유 .git",
        "공유 .git 변경 무시",
    ),
    # K16~K19
    (
        "src/agentflow/domain/plan.py",
        "    if len({k.lower() for k in keys}) != len(keys):",
        "    if len(set(keys)) != len(keys):",
        "대소문자 무시 키 중복 허용",
    ),
    ("src/agentflow/git/repo.py", ' or p.name.endswith(".lock"):', ":", "잠금 파일 오탐"),
    (
        "src/agentflow/git/repo.py",
        "            if path.resolve() not in registered:",
        "            if False:",
        "미등록 디렉터리 재사용",
    ),
    # K16~K19 재리뷰 지적
    (
        "src/agentflow/git/repo.py",
        '        h.update(b"META" + _read_or_marker(self.root / f"{wt.path.name}.base"))',
        "        pass",
        "기준 SHA 메타 파일 지문 제외",
    ),
    (
        RUNNER,
        "            elif task.base_sha != wt.base_sha:",
        "            elif False:",
        "DB 기준 SHA 대조 제거",
    ),
    (
        "src/agentflow/git/repo.py",
        '        "GIT_CONFIG_GLOBAL": os.devnull,\n',
        "",
        "전역 git 설정 읽기",
    ),
    # 보안 hold, 고아 복구(AF-10), ABA
    (
        "src/agentflow/orchestration/planning.py",
        "and all_verified and t.hold_reason is None:",
        "and all_verified:",
        "hold 무시하고 ready",
    ),
    (
        RUNNER,
        "                task.hold_reason = reason\n",
        "                pass\n",
        "보안 차단 hold 미설정",
    ),
    (
        RUNNER,
        "            recover_orphans(s, project_id, self._config.run_lease_sec)\n",
        "",
        "시작 시 고아 복구 제거",
    ),
    (
        RUNNER,
        "        elif TaskStatus(dep.status) in IN_FLIGHT and not _owner_alive(",
        "        elif False and not _owner_alive(",
        "무효화 시 죽은 실행의 후속 작업 방치",
    ),
    (
        RUNNER,
        "    if current != snapshot:\n        return False\n",
        "",
        "선행 ABA 무시",
    ),
    # M3 교차 모델 리뷰 지적
    (
        RUNNER,
        'tampered = "리뷰 중 스냅샷 복사본 변경 감지 (AC-07.4)" if changed else None',
        "tampered = None",
        "리뷰 중 복사본 변경 무시",
    ),
    (RUNNER, "if round_no == 1 and retryable:", "if False:", "리뷰어 재실행 제거"),
    (
        RUNNER,
        "feedback = [*decision.feedback, *gate_findings]",
        "feedback = list(decision.feedback)",
        "리뷰 실패 시 검사 결과 누락",
    ),
    (
        RUNNER,
        "feedback: list[Finding] = self._load_feedback(task_id)",
        "feedback: list[Finding] = []",
        "재개 시 피드백 유실",
    ),
    (RUNNER, "            if missing:", "            if False:", "필수 검사 누락 허용"),
    (
        CHECKS,
        "os.killpg(proc.pid, signal.SIGKILL)  # 손자",
        "proc.kill()  # 손자",
        "시간 초과 시 손자 프로세스 방치",
    ),
    (
        CHECKS,
        'and lines[0].endswith(f"No module named {spec.argv[2]}")',
        "and False",
        "모듈 없음을 일반 실패로",
    ),
    (
        "src/agentflow/git/repo.py",
        'h.update(b"F" + rel + b"\\0" + perm + digest)',
        'h.update(b"F" + rel + b"\\0" + digest)',
        "파일 모드 변경 무시",
    ),
    ("src/agentflow/agents/claude_code.py", 'r"\\b429\\b|"', 'r""', "429 한도 초과 미분류"),
    (RUNNER, '        attempt.status = "failed"', "        pass", "무효 출력 attempt를 성공으로"),
    # M3 교차 모델 리뷰 1회차 수정 사항 (docs/reviews/M3-AF-07-08-09/round1)
    (REPO, 'h.update(b"D" + rel + b"\\0" + perm)', 'h.update(b"D" + rel)', "B2 디렉터리 권한 무시"),
    (REPO, 'entry(root, b".")', "pass", "B2 루트 권한 무시"),
    (
        RUNNER,
        'cross, basis = True, "model"',
        'cross, basis = False, "model"',
        "B3 모델 차이를 교차로 안 봄",
    ),
    (
        CHECKS,
        "        return None  # 오류 메시지를 버전으로 저장하지 않는다 (B4)\n",
        "",
        "B4 버전 조회 종료 코드 무시",
    ),
    (
        CHECKS,
        "        if s.version_argv is not None and version is None:",
        "        if False:",
        "B4 버전 없음을 통과로",
    ),
    (
        CHECKS,
        "sys.path.append(os.getcwd())\nrunpy",
        "sys.path.insert(0, os.getcwd())\nrunpy",
        "B6 저장소 경로를 맨 앞에",
    ),
    (
        CHECKS,
        '[python, "-I", "-B", "-c", _LAUNCHER',
        '[python, "-B", "-c", _LAUNCHER',
        "B6 격리 모드 제거",
    ),
    (
        GATE,
        "        if requested and not review.findings:",
        "        if False:",
        "B7 빈 수정 요청 통과",
    ),
    (
        RUNNER,
        "            if env_error is not None or isinstance(gate, _EnvError):",
        "            if isinstance(gate, _EnvError):",
        "B8 리뷰어 차단 무시",
    ),
    (
        RUNNER,
        "            if not hold and (tamper := guard()) is not None:",
        "            if False:",
        "A1 리뷰 후 공유 .git 검사 제거",
    ),
    (
        RUNNER,
        '                a.status, a.ended_at, a.error = "failed", utcnow(), '
        '"취소됨 (다른 호출 실패)"',
        "                pass",
        "A2 취소된 시도 방치",
    ),
    (
        CHECKS,
        "    except (OSError, ValueError) as exc:\n        # 없는 경로뿐",
        "    except (FileNotFoundError, ValueError) as exc:\n        # 없는 경로뿐",
        "A4 실행 권한 없음 미처리",
    ),
    (
        RUNNER,
        "                self._save_feedback(task_id, feedback)  # 다른 실패 경로와 같이 저장 (A8)",
        "                pass",
        "A8 통합 실패 피드백 미저장",
    ),
    # M3 교차 모델 리뷰 2회차 수정 사항 (docs/reviews/M3-AF-07-08-09/round2)
    (
        RUNNER,
        "                self._invalidate_reviews("
        "ctx.task_id, sha, review_failure, review_attempts)",
        "                pass",
        "R2 변조 후 리뷰 유효 유지",
    ),
    (
        RUNNER,
        "            if wt is not None and tree_hash(wt.path) != wt_before:",
        "            if False:",
        "R2 구현 worktree 변경 무시",
    ),
    (
        RUNNER,
        "                required |= set(REQUIRED_CHECKS)",
        "                pass",
        "R2 필수 검사 하한 제거",
    ),
    (
        RUNNER,
        "            if no_version and not config.allow_reduced_checks:",
        "            if False:",
        "R2 버전 명령 없는 검사 허용",
    ),
    (
        RUNNER,
        "        except Exception as exc:\n            # 어댑터의",
        "        except ZeroDivisionError as exc:\n            # 어댑터의",
        "R2 어댑터 예외 전파",
    ),
    (
        RUNNER,
        "                    await asyncio.to_thread(shutil.rmtree, copy_dir, True)",
        "                    pass",
        "R2 리뷰 복사본 방치",
    ),
    # M3 교차 모델 리뷰 3회차 수정 사항 (docs/reviews/M3-AF-07-08-09/round3)
    (
        RUNNER,
        "                results += await run_checks("
        "[spec], cwd or self._config.workdir, log_dir)\n",
        "                results += await run_checks(\n"
        "                    self._config.checks[len(results) :], "
        "cwd or self._config.workdir, log_dir\n"
        "                )\n                break\n",
        "R3 검사들이 복사본 공유",
    ),
    (
        RUNNER,
        "                tamper = guard()\n",
        "                tamper = None\n",
        "R3 검사 후 감시 제거",
    ),
    (
        RUNNER,
        "                env_error = review_failure\n",
        "                return self._block(run_id, task_id, review_failure)\n",
        "R3 복사본 준비 실패 시 검사 생략",
    ),
    (
        RUNNER,
        "                        attempt_log.append(attempt_id)",
        "                        pass",
        "R3 재호출 전 변조 시 끝난 호출 유효",
    ),
    (
        RUNNER,
        'is_fake=bool(getattr(adapter, "is_fake_adapter", False)),  # 3회차 A',
        "is_fake=False,",
        "R3 Fake 타임아웃을 실제로",
    ),
    (
        "src/agentflow/agents/base.py",
        "model.model_validate_json(result.raw_output, strict=True)",
        "model.model_validate_json(result.raw_output, strict=False)",
        "R3 느슨한 타입 변환",
    ),
    (
        RUNNER,
        "            if spoofed and not config.allow_reduced_checks:",
        "            if False:",
        "R3 필수 이름 명령 위조 허용",
    ),
    (
        CHECKS,
        'module_missing = code == _MISSING_EXIT and f"{_MISSING_MARK}{spec.module}" in text',
        'module_missing = not passed and f"No module named {spec.module}" in text',
        "R3 출력 문구로 도구 없음 판정",
    ),
    # M3 교차 모델 리뷰 4회차 수정 사항 (docs/reviews/M3-AF-07-08-09/round4)
    # "변조 호출 즉시 무효 기록"은 6회차 수정 뒤 중복이 되어 코드와 변형을 함께 지웠다
    (
        REPO,
        '    "**/conftest.py", "**/pyproject.toml", ',
        '    "**/pyproject.toml", ',
        "R4 conftest 쓰기 허용",
    ),
    (
        RUNNER,
        "                    and self._review_problem(result, role, ctx.key, sha) is not None",
        "                    and False",
        "R4 리뷰 출력 오류 재시도 안 함",
    ),
    (
        RUNNER,
        "                elif final and isinstance(item, InvalidReview):",
        "                elif False:",
        "R4 무효 리뷰를 구현 결함으로",
    ),
    (
        CHECKS,
        "        and spec.argv == canon.argv",
        "        and spec.argv[:6] == canon.argv[:6]",
        "R4 필수 검사 인자 미비교",
    ),
    (RUNNER, "        if dupes:", "        if False:", "R4 검사 이름 중복 허용"),
    (
        RUNNER,
        "text, log))\n                continue",
        "text, log))\n                raise",
        "R4 복사본 실패 시 남은 검사 중단",
    ),
    (
        "src/agentflow/agents/codex.py",
        'return result.model_copy(update={"model": request.model}) if request.model else result',
        "return result",
        "R4 Codex 요청 모델 미기록",
    ),
    # D9 결정과 M3 교차 리뷰 5회차 수정 사항 (docs/reviews/M3-AF-07-08-09/round5)
    (
        RUNNER,
        "defer_log=role in REVIEWER_ROLES,",
        "defer_log=False,",
        "D9 리뷰 로그 즉시 기록 요청",
    ),
    (
        RUNNER,
        "                    pending_logs.append((role, attempt_id, result))",
        "                    self._flush_review_logs(ctx, [(role, attempt_id, result)])",
        "D9 리뷰 로그를 회차 중에 씀",
    ),
    (
        RUNNER,
        "            for item in supp.file_level\n",
        "            for item in []\n",
        "D9 파일 수준 억제 통과",
    ),
    (
        RUNNER,
        "        if supp is not None:\n            # 두 리뷰어에게",
        "        if False:\n            # 두 리뷰어에게",
        "D9 억제 목록 리뷰어 미전달",
    ),
    (
        REPO,
        '        if leaked := config_in_ancestors(self.export_root / "x"):',
        "        if False:",
        "R5 복사본 상위 설정 허용",
    ),
    (
        REPO,
        'else Path(tempfile.mkdtemp(prefix="agentflow-exports-")).resolve()',
        'else self.root / "exports"',
        "R5 복사본을 작업 공간 아래에",
    ),
    (
        RUNNER,
        "        if config.allow_reduced_checks and real:",
        "        if False:",
        "R5 실제 어댑터에 축소 검사 허용",
    ),
    (
        RUNNER,
        "                        _check_interpreter(c.argv[0], config.workspace)",
        "                        pass",
        "R5 인터프리터 확인 제거",
    ),
    (
        REPO,
        '"--untracked-files=all", "--ignored=matching"]',
        '"--untracked-files=all"]',
        "R5 무시된 파일 감시 제거",
    ),
    (
        RUNNER,
        "            except* Exception as eg:",
        "            except* ZeroDivisionError as eg:",
        "R5 리뷰 기타 예외 전파",
    ),
    (
        "src/agentflow/agents/claude_code.py",
        "key=_model_weight)[0]",
        "key=lambda kv: 0)[0]",
        "R5 Claude 첫 모델 기록",
    ),
    # M3 교차 모델 리뷰 6회차 수정 사항 (docs/reviews/M3-AF-07-08-09/round6)
    # "로그 기록 실패가 원래 예외를 가림" 변형은 넣지 않는다: 리뷰 후 항상 감시가 같은 변조를
    # 같은 사유로 다시 잡아 밖에서 구별되지 않는다 (response.md 참고)
    (
        REPO,
        '    "**/pytest.toml", "**/.pytest.toml", "**/.pytest.ini",\n',
        "",
        "R6 pytest 9 설정 파일 허용",
    ),
    (
        REPO,
        "            except OSError as exc:\n                # 읽을 수 없는",
        "            except ZeroDivisionError as exc:\n                # 읽을 수 없는",
        "R6 지문 읽기 오류로 죽음",
    ),
    (
        RUNNER,
        "        except Exception:\n            return True",
        "        except ZeroDivisionError:\n            return True",
        "R6 지문 예외를 변조로 안 봄",
    ),
    (
        "src/agentflow/agents/codex.py",
        '            "--output-schema", str(schema_file),\n        ]  # fmt: skip',
        '            "--output-schema", str(schema_file), "-o", str(schema_file) + ".last",\n'
        "        ]  # fmt: skip",
        "R6 Codex 최종 출력 파일 사용",
    ),
    (
        RUNNER,
        "                if request.defer_log and result.error",
        "                if False and result.error",
        "R6 리뷰어 오류 본문 즉시 기록",
    ),
    (
        RUNNER,
        "            if not hold and (tamper := guard()) is not None:",
        "            if review_failure is None and (tamper := guard()) is not None:",
        "R6 리뷰 오류 시 변조 확인 생략",
    ),
    (
        RUNNER,
        "            if (tamper := guard()) is not None:\n                # 앞 검사",
        "            if False:\n                # 앞 검사",
        "R6 검사 사이 감시 제거",
    ),
    (
        RUNNER,
        "                except GitError as exc:\n                    # 이 리뷰어만",
        "                except ZeroDivisionError as exc:\n                    # 이 리뷰어만",
        "R6 복사본 실패로 상대 리뷰 취소",
    ),
    # M3 교차 모델 리뷰 7회차 수정 사항 (docs/reviews/M3-AF-07-08-09/round7)
    (
        RUNNER,
        "                and not self._halt_on_hold(run_id, project_id)\n",
        "                and True\n",
        "R7 보안 보류 중 다른 작업 실행",
    ),
    (CHECKS, " and (log_dir is None or log_path is not None)", "", "R7 로그 없는 검사 통과"),
    (
        CHECKS,
        "    except OSError:\n        return None\n    return str(path)",
        "    except ZeroDivisionError:\n        return None\n    return str(path)",
        "R7 검사 로그 실패로 검증 중단",
    ),
    (
        RUNNER,
        "                except OSError as exc:\n                    # 로그를 못 써도",
        "                except ZeroDivisionError as exc:\n                    # 로그를 못 써도",
        "R7 리뷰 로그 실패로 무효 기록 중단",
    ),
    (
        RUNNER,
        "self._store_check_results(ctx, sha, is_fake, results)  # 이미 실행한 증거는 남긴다",
        "pass",
        "R7 보류 전 검사 증거 버림",
    ),
    (
        RUNNER,
        "            except Exception as exc:\n                # 감시 기준을 못 잡으면",
        "            except ZeroDivisionError as exc:\n                # 감시 기준을 못 잡으면",
        "R7 감시 기준 오류로 죽음",
    ),
    # M3 교차 모델 리뷰 8회차 수정 사항 (docs/reviews/M3-AF-07-08-09/round8)
    (
        RUNNER,
        '                supp = Suppressions(file_level=[f"검사 억제를 확인하지 못함: {exc}"])',
        '                return self._block(run_id, task_id, f"검사 억제 확인 실패: {exc}")',
        "R8 억제 조회 실패 시 리뷰와 검사 생략",
    ),
    (
        RUNNER,
        "                if pending:",
        "                if False:",
        "R8 환경 차단 시 결함 피드백 유실",
    ),
    (
        RUNNER,
        "            if len(called) < len(outcomes):",
        "            if False:",
        "R8 호출 안 된 리뷰어를 교차 판정에 포함",
    ),
    (
        CHECKS,
        "        # 실행이 취소되어도 구현 코드를 돌리는 검사 프로세스를 "
        "감시 없이 남기지 않는다 (8회차 A)\n"
        "        with contextlib.suppress(ProcessLookupError, PermissionError):\n"
        "            os.killpg(proc.pid, signal.SIGKILL)",
        "        pass",
        "R8 취소된 검사 프로세스 방치",
    ),
    # M3 교차 모델 리뷰 9회차 수정 사항 (docs/reviews/M3-AF-07-08-09/round9)
    (
        RUNNER,
        '(변조 의심, 보안)"\n'
        "                return self._block(run_id, task_id, reason, hold=True)",
        '(변조 의심, 보안)"\n                return self._block(run_id, task_id, reason)',
        "R9 감시 기준 실패를 일반 차단으로",
    ),
    (
        RUNNER,
        "            if not r.passed\n            and r.exit_code is not None",
        "            if False\n            and r.exit_code is not None",
        "R9 환경 오류 시 검사 결함 유실",
    ),
    (
        REPO,
        'if mode == "120000" and not Path(os.path.realpath(dest / rel)).is_relative_to(root):',
        "if False:",
        "R9 링크 조합 탈출 허용",
    ),
    (
        RUNNER,
        "if resolved.is_relative_to(area) or absolute.is_relative_to(area):",
        "if resolved.is_relative_to(area):",
        "R9 가상환경 링크 인터프리터 허용",
    ),
    (
        REPO,
        "IndexError, RuntimeError) as exc:",
        "IndexError) as exc:",
        "R10 순환 링크 예외 미처리",
    ),
    (
        RUNNER,
        "        if bad_names:",
        "        if False:",
        "R10 검사 이름 형식 미확인",
    ),
    (
        CHECKS,
        r'CHECK_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")',
        r'CHECK_NAME_RE = re.compile(r"[A-Za-z0-9./][A-Za-z0-9./_-]{0,63}")',
        "R10 경로 문자 이름 허용",
    ),
    (
        CHECKS,
        "    if CHECK_NAME_RE.fullmatch(name) is None:\n        return None",
        "    if False:\n        return None",
        "R10 로그 쓰기 이름 미확인",
    ),
    (
        RUNNER,
        "(r.version_missing and (r.timed_out or r.exit_code != 0))",
        "False",
        "R10 버전 조회 실패 시 검사 결함 유실",
    ),
    (
        RUNNER,
        "(r.version_missing and (r.timed_out or r.exit_code != 0))",
        "r.version_missing",
        "R10 통과한 검사를 결함으로 전달",
    ),
    (
        REPO,
        '        if leaked := config_in_ancestors(dest / "x"):',
        "        if False:",
        "R10 복사본 상위 설정 재확인 생략",
    ),
    (
        RUNNER,
        "is_fake = impl_result.is_fake or reviews_fake or self._config.workspace is None",
        "is_fake = impl_result.is_fake or reviews_fake",
        "R11 격리 없는 실행을 실제 증거로",
    ),
    (
        RUNNER,
        "        if not config.checks:",
        "        if False:",
        "R11 빈 검사 목록 허용",
    ),
    (
        RUNNER,
        "        if empty_argv:",
        "        if False:",
        "R11 빈 명령 검사 허용",
    ),
    (
        CHECKS,
        '        text = "실행 명령이 비어 있음"',
        "        raise IndexError",
        "R11 빈 명령 예외 전파",
    ),
    (
        RUNNER,
        "usage = _numbers_only(result.usage) if result.usage else None",
        "usage = result.usage or None",
        "R11 usage 문자열 저장",
    ),
    (
        RUNNER,
        "            if not r.passed and r.exit_code is None and not r.tool_missing\n",
        "            if False\n",
        "R11 종료 코드 없는 실패를 통과로",
    ),
    (
        BASE,
        "    except ValueError as exc:\n        # JSONDecodeError",
        "    except json.JSONDecodeError as exc:\n        # JSONDecodeError",
        "R12 긴 정수 JSON 오류 전파",
    ),
    (
        CHECKS,
        "    except (OSError, ValueError) as exc:\n        # 없는",
        "    except OSError as exc:\n        # 없는",
        "R12 NUL 인자 예외 전파",
    ),
    (
        GATE,
        "        advisory.extend(f for f in review.findings if not is_blocking(f))",
        "        advisory.extend([])",
        "R12 비차단 결함 피드백 누락",
    ),
    (
        RUNNER,
        "            if snapshot.path_violation is not None:",
        "            if False:",
        "R12 경로 위반 수정본 통과",
    ),
    (
        CHECKS,
        "            except (OSError, ValueError):\n                return None",
        "            except OSError:\n                return None",
        "R13 버전 조회 ValueError 전파",
    ),
    (
        GATE,
        "    if reasons:\n        # 수정 회차가 되면",
        "    if False:\n        # 수정 회차가 되면",
        "R13 pass 리뷰의 비차단 결함 누락",
    ),
    (
        RUNNER,
        "            if not request.defer_log:\n                a.usage_json",
        "            if True:\n                a.usage_json",
        "R14 리뷰어 usage와 모델을 회차 중 저장",
    ),
    (
        CHECKS,
        "                    await asyncio.wait_for(proc.wait(), timeout=10)",
        "                    await proc.wait()",
        "R14 버전 조회 시간 초과 후 무한 대기",
    ),
    (
        RUNNER,
        "feedback = [*gate_findings, *decision.advisory]",
        "feedback = gate_findings",
        "R14 검사 실패 시 리뷰 비차단 결함 누락",
    ),
    (
        RUNNER,
        "            elif not reviewed:",
        "            elif False:",
        "R15 유효 리뷰 없는 리뷰어도 교차 모델로 기록",
    ),
    (
        RUNNER,
        "                if decision.passed:\n                    # 리뷰는",
        "                if pending and decision.passed:\n                    # 리뷰는",
        "R15 도구 미설치만으로 차단 시 비차단 결함 누락",
    ),
    (
        RUNNER,
        "        return _Snap(snap.sha, violation, output_error)",
        "        return output_error or _Snap(snap.sha, violation, output_error)",
        "R15 출력 오류 수정본의 리뷰와 검사 생략",
    ),
    (
        BASE,
        "    except RecursionError as exc:",
        "    except ZeroDivisionError as exc:",
        "R15 깊은 중첩 JSON이 실행 예외로 샘",
    ),
    (
        RUNNER,
        "        return None if text is None else bounded(redact(text), FINDING_TEXT_LIMIT)",
        "        return None if text is None else bounded(text, FINDING_TEXT_LIMIT)",
        "R15 리뷰 결함 문구의 비밀값 마스킹 누락",
    ),
    (
        RUNNER,
        '                payload["cross_model"] = False\n',
        "",
        "R16 무효가 된 리뷰 쌍의 교차 모델 기록 유지",
    ),
    (
        CHECKS,
        '"--no-cache", "--no-respect-gitignore", ".")',
        '"--no-cache", ".")',
        "R17 Ruff가 .ignore를 따라 파일을 건너뜀",
    ),
    (
        "src/agentflow/agents/claude_code.py",
        '            "--setting-sources", "user",\n',
        "",
        "K29 Claude가 작업 공간의 훅 설정을 읽음",
    ),
    (
        "src/agentflow/agents/claude_code.py",
        '            "--strict-mcp-config",\n',
        "",
        "K29 Claude가 작업 공간의 MCP 설정을 읽음",
    ),
    (REPO, '"**/.claude/**", ', "", "K29 .claude 설정 변경 허용"),
    (REPO, '"**/.mcp.json", ', "", "K29 .mcp.json 변경 허용"),
    (REPO, '"**/.codex/**", ', "", "K29 .codex 설정 변경 허용"),
    (
        RUNNER,
        "                if owner != run_id:\n",
        "                if False:\n",
        "AF10 소유권 확인 생략",
    ),
    (
        RUNNER,
        "            if won is None:\n"
        "                return TaskStatus(s.get_one(Task, task_id).status), False\n",
        "            if won is None:\n"
        "                return TaskStatus(s.get_one(Task, task_id).status), True\n",
        "AF10 선점에 진 실행도 진행",
    ),
    (
        RUNNER,
        "    task.owner_run_id = None\n    apply_event",
        "    apply_event",
        "AF10 고아 복구가 소유권을 회수하지 않음",
    ),
    (
        RUNNER,
        "            _FENCE.set((run_id, task_id))",
        "            pass",
        "AF10 선점 뒤 소유권 표시 생략",
    ),
    (
        RUNNER,
        "        if _lease_expired(orphan, now):\n",
        "        if False:\n",
        "AF10 lease 만료 attempt를 고아로 보지 않음",
    ),
    (
        RUNNER,
        "        if task.id in expired_tasks:\n",
        "        if False:\n",
        "AF10 lease 만료 작업을 복구하지 않음",
    ),
    (
        RUNNER,
        "                lease_until=utcnow() + timedelta(seconds=self._config.lease_sec),\n",
        "",
        "AF10 의도 기록에 lease 없음",
    ),
    (
        RUNNER,
        "                self.heartbeat_failures += 1\n",
        "                raise\n",
        "K30 heartbeat 예외로 루프 종료",
    ),
    (
        RUNNER,
        "            resumed = self._resume_integration(run_id, ctx)\n",
        "            resumed = None\n",
        "AF10 재시작 시 통합 마커 무시",
    ),
    (
        RUNNER,
        '        if state == "intent":\n',
        "        if False:\n",
        "AF10 통합 여부 모름을 완료로 처리",
    ),
    (
        RUNNER,
        'commit_sha=sha, state="intent", run_id=run_id,',
        'commit_sha=sha, state="integrated", run_id=run_id,',
        "AF10 통합 호출 전 의도 대신 완료로 기록",
    ),
    (
        RUNNER,
        "                s.delete(marker)  #",
        "                pass  #",
        "AF10 실패한 통합의 마커 유지",
    ),
    (
        RUNNER,
        '                .values(state="verified")\n',
        '                .values(state="integrated")\n',
        "AF10 VERIFIED와 마커 완료 분리",
    ),
    (
        RUNNER,
        '                    .values(state="superseded")\n',
        '                    .values(state="integrated")\n',
        "AF10 선행이 바뀐 통합을 재개 대상으로 유지",
    ),
    (
        RUNNER,
        "                refresh_readiness(s, s.get_one(Task, ctx.task_id).project_id)\n",
        "",
        "AF10 선행 교체 뒤 준비 상태 미갱신",
    ),
    (
        RUNNER,
        "            active[2].cancel()\n",
        "            pass\n",
        "AF10R1 소유권 상실 뒤 진행 중 호출 유지",
    ),
    # "AF10R1 소유권 잃은 실행이 다음 작업 선점"(run_project 반복의 _revoked 확인 제거)은 4회차
    # 대응 뒤 겹친 방어선이 되어 뺐다. 회수된 실행이 다음 작업을 골라도 _claim이 자기 실행 상태를
    # 보고 아무것도 쓰지 않고 지며, 진 작업은 다시 고르지 않아 반복이 끝난다. DB에서 구별되는
    # 차이가 없다 (학습 19와 같은 처리, docs/evidence/m4/mutation-check-af10-r4.txt)
    (
        RUNNER,
        '.where(Run.id == run_id, Run.status == "running")',
        ".where(Run.id == run_id)",
        "AF10R1 회수된 실행의 선점 허용",
    ),
    (
        RUNNER,
        "            if lost is not None:\n                raise lost\n",
        "",
        "AF10R1 리뷰 중 소유권 상실을 리뷰 오류로",
    ),
    (
        RUNNER,
        'marker.state in ("integrated", "verified")',
        'marker.state in ("integrated", "verified", "superseded")',
        "AF10R1 superseded 마커를 재통합 없이 되살림",
    ),
    (
        RUNNER,
        '            if run.status == "running" and run_id not in self._revoked:',
        "            if True:",
        "AF10R1 회수된 실행 기록 덮어씀",
    ),
    (
        RUNNER,
        "                    lost = self._lost_reason(s, run_id)\n",
        "                    lost = None\n",
        "AF10R1 heartbeat가 소유권 상실을 확인 안 함",
    ),
    (
        RUNNER,
        "                        run_id=run_id,\n"
        '                        event_type="ownership_lost",',
        "                        run_id=run_id,\n"
        "                        task_id=task_id,\n"
        '                        event_type="ownership_lost",',
        "AF10R1 소유권 상실을 작업 기록에 남김",
    ),
    (
        RUNNER,
        "    take_write_lock(session)\n",
        "",
        "AF10R2 복구가 읽은 뒤에야 잠금",
    ),
    (
        RUNNER,
        '                    lost = "heartbeat 갱신 실패로 lease 절반 경과, 스스로 멈춤"\n',
        "                    pass\n",
        "AF10R2 lease 자기 차단 없음",
    ),
    (
        "src/agentflow/procguard.py",
        "    libc.prctl(_PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)\n",
        "    pass\n",
        "AF10R2 부모 사망 신호 미설정",
    ),
    (
        "src/agentflow/agents/claude_code.py",
        "die_with_parent_hook(),  # 부모가 죽으면 같이 끝난다 (AF-10 2회차)",
        "None,  # 변형",
        "AF10R2 Claude CLI에 부모 사망 보호 없음",
    ),
    (
        "src/agentflow/agents/codex.py",
        "die_with_parent_hook(),  # 부모가 죽으면 같이 끝난다\n",
        "None,  # 변형\n",
        "AF10R2 Codex CLI에 부모 사망 보호 없음",
    ),
    (
        CHECKS,
        "die_with_parent_hook(),  # 부모가 죽으면 같이 끝난다 (AF-10 2회차)",
        "None,  # 변형",
        "AF10R2 검사에 부모 사망 보호 없음",
    ),
    (
        RUNNER,
        "            if task.owner_run_id not in (None, run_id) and _owner_alive(\n",
        "            if False and _owner_alive(\n",
        "AF10R2 다른 실행의 재시도 대기 변경",
    ),
    (
        RUNNER,
        "            task.owner_run_id = None\n",
        "",
        "AF10R2 죽은 실행의 재시도 대기 소유권 유지",
    ),
    (
        RUNNER,
        "    if attempt.pgid is not None and kill_group_if_same("
        "attempt.pgid, attempt.proc_start):\n",
        "    if False:\n",
        "AF10R3 고아 프로세스 그룹을 끝내지 않음",
    ),
    (
        "src/agentflow/agents/claude_code.py",
        "        report_spawn(proc.pid)  #",
        "        pass  #",
        "AF10R3 Claude 어댑터가 프로세스를 알리지 않음",
    ),
    (
        "src/agentflow/agents/codex.py",
        "            report_spawn(proc.pid)  #",
        "            pass  #",
        "AF10R3 Codex 어댑터가 프로세스를 알리지 않음",
    ),
    (
        RUNNER,
        "            with on_spawn(record_spawn):\n",
        "            with contextlib.nullcontext():\n",
        "AF10R3 attempt에 프로세스 그룹 미기록",
    ),
    (
        RUNNER,
        "            if holder.owner_run_id not in (None, run_id) and _owner_alive(\n",
        "            if False and _owner_alive(\n",
        "AF10R3 살아 있는 실행의 READY 작업 가져감",
    ),
    (
        RUNNER,
        "            task.owner_run_id = run_id\n",
        "",
        "AF10R3 재시도한 실행이 소유자가 되지 않음",
    ),
    (
        RUNNER,
        "            take_write_lock(s)\n            task = s.get_one(Task, task_id)\n",
        "            s.execute(update(Task).values(updated_at=utcnow()))\n"
        "            task = s.get_one(Task, task_id)\n",
        "AF10R3 남의 재시도 대기에 updated_at 기록",
    ),
    (
        "src/agentflow/procguard.py",
        "    if leader is None and not _group_members(pgid):\n        return False\n",
        "    if leader is None:\n        return False\n",
        "AF10R4 대표가 사라진 그룹의 손자를 남김",
    ),
    (
        "src/agentflow/procguard.py",
        "    if leader is not None and leader != start:\n",
        "    if False:\n",
        "AF10R4 재사용된 PID의 그룹도 종료",
    ),
    (
        RUNNER,
        '            if s.get_one(Run, run_id).status != "running":\n',
        "            if False:\n",
        "AF10R4 회수된 실행이 재시도 대기를 바꿈",
    ),
    (
        RUNNER,
        "                self._passed_over.setdefault(run_id, set()).add(task_id)\n",
        "",
        "AF10R4 남이 쥔 작업을 계속 다시 고름",
    ),
    (
        RUNNER,
        "                marker.run_id, marker.is_fake = run_id, is_fake\n",
        "",
        "AF10R4 재사용 마커에 옛 Fake 여부 유지",
    ),
    (
        RUNNER,
        "Baseline.project_id == project_id, Attempt",
        "Task.baseline_id == baseline_id, Attempt",
        "AF10R5 대체된 기준선의 만료 attempt를 남김",
    ),
    (
        RUNNER,
        "                    kill_group_if_same(pid, start)\n",
        "                    pass\n",
        "AF10R5 닫힌 attempt 뒤에 띄운 그룹을 남김",
    ),
    (
        RUNNER,
        "Attempt.status.in_(ACTIVE_ATTEMPT_STATUSES))\n                        .values(pgid",
        "Attempt.id == attempt_id)\n                        .values(pgid",
        "AF10R5 닫힌 attempt에 프로세스 기록",
    ),
    (
        CHECKS,
        "die_with_parent_hook(),  # 부모가 죽으면 같이 끝난다 (AF-10 5회차)",
        "None,  # 변형",
        "AF10R5 검사 버전 조회에 부모 사망 보호 없음",
    ),
    (
        "src/agentflow/agents/claude_code.py",
        "die_with_parent_hook(),  # 부모가 죽으면 같이 끝난다 (5회차)",
        "None,  # 변형",
        "AF10R5 Claude 버전 조회에 부모 사망 보호 없음",
    ),
    (
        "src/agentflow/agents/codex.py",
        "die_with_parent_hook(),  # 부모가 죽으면 같이 끝난다 (5회차)",
        "None,  # 변형",
        "AF10R5 Codex 버전 조회에 부모 사망 보호 없음",
    ),
]


TIMEOUT = 300


def _run_suite() -> tuple[int | None, str]:
    """테스트 묶음을 새 프로세스 그룹에서 돌린다. 시간 초과면 (None, 출력)."""
    argv = [UV, "run", "-q", "pytest", "-q", "-x", "-p", "no:cacheprovider"]
    # uv가 띄운 pytest 손자 프로세스까지 함께 끝내려고 그룹을 새로 만든다.
    # 예전에는 uv만 죽어 pytest가 남았고, 그 pytest가 파이프를 쥐고 있어 점검이 멈췄다
    proc = subprocess.Popen(  # noqa: S603
        argv,
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    try:
        out, _ = proc.communicate(timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        out, _ = proc.communicate()
        return None, out
    return proc.returncode, out


def main() -> int:
    for path, old, _new, desc in MUTANTS:  # 실행 전에 전부 확인해 중간 실패를 막는다
        count = (ROOT / path).read_text().count(old)
        if count != 1:
            print(f"변형 대상이 정확히 한 번 있어야 함: {desc} ({count}회)")
            return 2
    keys = sys.argv[1:]
    chosen = [m for m in MUTANTS if not keys or any(k in m[3] for k in keys)]
    results: list[tuple[str, bool, str]] = []
    for path, old, new, desc in chosen:
        p = ROOT / path
        orig = p.read_text()
        p.write_text(orig.replace(old, new))
        try:
            code, out = _run_suite()
        finally:
            p.write_text(orig)
        if code is None:
            # 변형이 테스트를 끝나지 않게 만들었다. 통과가 아니므로 잡힌 것으로 센다
            results.append((desc, True, f"시간 초과 ({TIMEOUT}초)"))
        else:
            lines = [ln for ln in out.splitlines() if "FAILED" in ln or "Error" in ln][:1]
            results.append((desc, code != 0, lines[0][:110] if lines else ""))
        d, k, line = results[-1]
        # 중간에 멈춰도 결과가 남도록 하나씩 바로 출력한다
        print(f"{d} | {'잡힘' if k else '놓침'} | {line}", flush=True)
    killed = sum(1 for _, k, _ in results if k)
    print(f"killed {killed} / {len(results)}")
    return 0 if killed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
