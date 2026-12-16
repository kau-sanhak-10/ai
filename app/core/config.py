from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """애플리케이션 설정. AWS 인증·리전은 boto3 기본 탐색에 맡긴다."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    app_env: Literal["local", "dev", "prod"] = "local"

    # 모델 연동 코드에서 settings.gemini_api_key.get_secret_value()로 읽는다
    gemini_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None

    # Spring → AI 전용 내부 접근 키. 프로덕션에서 반드시 설정.
    internal_key: SecretStr | None = None
    # 배포 시스템이 실제 적용 커밋·시각을 주입한다. 규칙 조회 시 검증한다.
    rules_commit_sha: str | None = None
    rules_deployed_at: str | None = None
    # GitHub 읽기 전용 토큰. Contents·Deployments 읽기 권한만 필요하다.
    rules_github_token: SecretStr | None = None
    rules_github_repository: str = Field(
        default="kau-sanhak-10/ai", pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"
    )
    rules_github_timeout_seconds: float = Field(default=10.0, gt=0, lt=30)
    # 실제 사용하는 매뉴얼 묶음의 불변 버전. 미연결 상태에서는 비운다.
    manual_version: str | None = Field(default=None, pattern=r"\S")
    # 기존 OpenAI 직접 API 실험용. FastAPI 서비스에서는 사용하지 않는다.
    openai_model: str | None = None
    bedrock_model_id: str | None = None
    photo_s3_bucket: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
    photo_s3_region: str = Field(default="ap-northeast-2", pattern=r"^[a-z]{2}(?:-[a-z]+)+-\d+$")
    photo_yolo_model: Path | None = None
    photo_yolo_prompts: Path | None = None
    photo_ocr_models_dir: Path | None = None
    photo_optics_dir: Path | None = None
    photo_lcd_dir: Path | None = None
    photo_cpu_threads: int = Field(default=2, ge=1)
    # Spring 시도당 30초보다 짧게 유지한다. 문자·사진 전체가 공유하고 내부 재시도는 없다.
    intake_timeout_seconds: float = Field(default=25.0, gt=0, lt=30)

    @model_validator(mode="after")
    def require_photo_config(self):
        if self.photo_lcd_dir and not self.photo_optics_dir:
            raise ValueError("LCD 판독에는 기존 사진 판독기 설정이 필요합니다")
        if any(
            (
                self.photo_s3_bucket,
                self.photo_yolo_model,
                self.photo_ocr_models_dir,
                self.photo_yolo_prompts,
                self.photo_optics_dir,
            )
        ) and not all((self.photo_s3_bucket, self.photo_yolo_model, self.photo_ocr_models_dir)):
            raise ValueError("사진 분석에는 S3 버킷, YOLO 모델, OCR 모델 경로가 필요합니다")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
