"""Long-lived objects shared by all requests, built once per process."""

from __future__ import annotations

from dataclasses import dataclass, field

from japanese_ai.core.config import Settings
from japanese_ai.infrastructure.auth import BackendAuthenticator
from japanese_ai.infrastructure.rate_limit import RateLimiter
from japanese_ai.model_registry.registry import ModelRegistry
from japanese_ai.orchestration.router import CapabilityRouter, InferenceSlots
from japanese_ai.orchestration.usage import UsageLedger
from japanese_ai.providers.base import ASRProvider
from japanese_ai.providers.factory import ProviderPool
from japanese_ai.services.accent.engine import AccentEngine
from japanese_ai.services.dictionary.store import Dictionary
from japanese_ai.services.language.analyzer import JapaneseAnalyzer
from japanese_ai.services.tts.service import TtsService
from japanese_ai.services.youtube.captions import CaptionCache
from japanese_ai.services.youtube.channels import ChannelDirectory, load_channels


@dataclass
class Container:
    settings: Settings
    registry: ModelRegistry
    pool: ProviderPool
    router: CapabilityRouter
    ledger: UsageLedger
    analyzer: JapaneseAnalyzer
    authenticator: BackendAuthenticator
    channels: ChannelDirectory
    dictionary: Dictionary
    accent: AccentEngine
    tts: TtsService
    limiter: RateLimiter = field(default_factory=RateLimiter)
    captions: CaptionCache = field(default_factory=CaptionCache)

    @classmethod
    def build(
        cls,
        settings: Settings,
        *,
        provider_overrides: dict[str, ASRProvider] | None = None,
        authenticator: BackendAuthenticator | None = None,
    ) -> Container:
        registry = ModelRegistry.load(settings.models_file)
        pool = ProviderPool(settings, overrides=provider_overrides)
        ledger = UsageLedger()
        router = CapabilityRouter(
            registry,
            pool,
            ledger,
            InferenceSlots(settings.max_concurrent_inference, settings.inference_queue_timeout_seconds),
            primary_overrides={"asr": settings.asr_model, "pronunciation": settings.pronunciation_model},
            expose_failure_details=settings.env != "production",
        )
        return cls(
            settings=settings,
            registry=registry,
            pool=pool,
            router=router,
            ledger=ledger,
            analyzer=JapaneseAnalyzer(),
            dictionary=Dictionary(settings.dictionary_file),
            accent=AccentEngine(settings.accent_engine_url, timeout_seconds=settings.accent_timeout_seconds),
            tts=TtsService(settings),
            channels=ChannelDirectory(
                load_channels(settings.youtube_channels_file),
                timeout_seconds=settings.youtube_timeout_seconds,
            ),
            authenticator=authenticator or BackendAuthenticator(settings),
            captions=CaptionCache(
                directory=settings.youtube_captions_dir,
                disk_ttl_seconds=settings.youtube_captions_disk_days * 86400,
            ),
        )

    async def aclose(self) -> None:
        await self.pool.aclose()
        await self.authenticator.aclose()
        await self.channels.aclose()
        await self.accent.aclose()
