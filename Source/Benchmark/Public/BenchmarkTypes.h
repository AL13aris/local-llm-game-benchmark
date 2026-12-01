#pragma once

#include "CoreMinimal.h"
#include "BenchmarkTypes.generated.h"

UENUM(BlueprintType)
enum class EBenchmarkQuestType : uint8
{
    Fetch,
    Sell
};

// 실험 중 게임 재고를 다시 조회하지 않는 고정 의뢰 입력이다.
USTRUCT(BlueprintType)
struct BENCHMARK_API FBenchmarkDialogueCase
{
    GENERATED_BODY()
    UPROPERTY(EditAnywhere, BlueprintReadWrite) FString CaseID = TEXT("fetch_cloth_01");
    UPROPERTY(EditAnywhere, BlueprintReadWrite) FString MerchantID = TEXT("merchant_01");
    UPROPERTY(EditAnywhere, BlueprintReadWrite) FString Personality = TEXT("근면하고 직설적인");
    UPROPERTY(EditAnywhere, BlueprintReadWrite) EBenchmarkQuestType QuestType = EBenchmarkQuestType::Fetch;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) FString ItemID = TEXT("Cloth");
    UPROPERTY(EditAnywhere, BlueprintReadWrite) FString ItemDisplayName = TEXT("옷감");
    UPROPERTY(EditAnywhere, BlueprintReadWrite) int32 TargetAmount = 5;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) FString ExtraContext;
};

// 기본값은 개발 확인용이며 논문 본 실험의 확정 조건이 아니다.
USTRUCT(BlueprintType)
struct BENCHMARK_API FBenchmarkSettings
{
    GENERATED_BODY()
    UPROPERTY(EditAnywhere, BlueprintReadWrite) bool bUseMock = true;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) bool bDevelopmentRun = true;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) bool bStream = false;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) bool bUseFallback = true;
    UPROPERTY(EditAnywhere, BlueprintReadWrite)
    FString Endpoint = TEXT("http://127.0.0.1:8080/v1/chat/completions");
    UPROPERTY(EditAnywhere, BlueprintReadWrite) FString HealthURL = TEXT("http://127.0.0.1:8080/health");
    UPROPERTY(EditAnywhere, BlueprintReadWrite) FString SlotsURL = TEXT("http://127.0.0.1:8080/slots");
    UPROPERTY(EditAnywhere, BlueprintReadWrite) FString ModelID = TEXT("UNSELECTED");
    UPROPERTY(EditAnywhere, BlueprintReadWrite) FString ModelFile;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) FString RuntimeVersion;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) FString ServerArguments;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) FString ConditionID = TEXT("E1_development");
    UPROPERTY(EditAnywhere, BlueprintReadWrite) FString EnvironmentID = TEXT("E1");
    UPROPERTY(EditAnywhere, BlueprintReadWrite) bool bCachePrompt = false;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) int32 MainSeedBase = 1001;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) int32 WarmupSeedBase = 9001;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) int32 SpeedProbeSeedBase = 9101;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) int32 RetrySeedOffset = 10000;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) int32 MaxTokens = 200;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) float Temperature = 0.7f;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) float RepeatPenalty = 1.3f;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) int32 RepeatCount = 1;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) int32 WarmupCount = 0;
    // Positive totals override legacy per-case repeat counts.
    UPROPERTY(EditAnywhere, BlueprintReadWrite) int32 TotalRequestCount = 0;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) int32 WarmupRequestCount = 0;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) bool bEnableSpeedGate = false;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) int32 SpeedProbeCount = 3;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) float MinTokensPerSecond = 5.f;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) int32 MaxRetries = 1;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) float AttemptTimeoutSeconds = 30.f;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) float RequestTimeoutSeconds = 90.f;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) float IdleTimeoutSeconds = 30.f;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) float UIAcknowledgementTimeoutSeconds = 5.f;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) float CooldownSeconds = 1.f;
    UPROPERTY(EditAnywhere, BlueprintReadWrite) float MockDelaySeconds = 0.1f;
    UPROPERTY(EditAnywhere, BlueprintReadWrite)
    TArray<FBenchmarkDialogueCase> Cases = {FBenchmarkDialogueCase()};
};

// 음수 시각/수치는 미측정이다. 직렬화 시 null로 변환한다.
struct FBenchmarkAttemptResult
{
    FString RequestID, RawResponse, Payload, Error, FinishReason, Content, Reasoning;
    int32 AttemptIndex = 0, RequestedSeed = 0;
    int32 HttpStatus = 0;
    double SentAt = -1, FirstContentAt = -1, EndedAt = -1;
    double PredictedTokens = -1, PredictedMs = -1, PromptTokens = -1, CacheTokens = -1;
    bool bTransportSuccess = false;
    bool bProtocolValid = false;
};

struct FBenchmarkRequestResult
{
    FString RequestID, CaseID, Phase, Status = TEXT("Running"), Source = TEXT("None"), Error, Dialogue;
    int32 RepeatIndex = 0, RequestedSeed = 0, AttemptCount = 0;
    double StartedAt = -1, InteractionAt = -1, ValidatedAt = -1, PresentedAt = -1, EndedAt = -1;
    bool bLLMSucceeded = false, bPresented = false, bRequiresPresentation = true, bWarmup = false,
         bSpeedProbe = false;
};

struct FBenchmarkTask
{
    FBenchmarkDialogueCase Case;
    FString Phase;
    int32 RepeatIndex = 0;
    bool bWarmup = false;
    bool bSpeedProbe = false;
    int32 RequestedSeed = 0;
};
