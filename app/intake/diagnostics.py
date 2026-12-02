"""AI-08: 요청 하나의 실패 단계와 확인된 버전만 보관한다."""

from dataclasses import dataclass

from app.common.response import AnalysisFailure, AnalysisStage
from app.intake.context import PROMPT_VERSION


@dataclass
class AnalysisProgress:
    manual_version: str | None = None
    rule_version: str | None = None
    stage: AnalysisStage | None = None
    provider: object | None = None

    def enter_stage(self, stage: AnalysisStage) -> None:
        self.stage = stage

    def failure(self) -> AnalysisFailure:
        # 모델 ID 설정·클라이언트 생성만으로 실제 호출했다고 표시하지 않는다.
        called = getattr(self.provider, "model_calls", 0) > 0
        return AnalysisFailure(
            failedStage=self.stage,
            promptVersion=PROMPT_VERSION,
            ruleVersion=self.rule_version,
            manualVersion=self.manual_version,
            modelName=getattr(self.provider, "model", None) if called else None,
        )
