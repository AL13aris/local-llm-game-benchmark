#include "BenchmarkConfigData.h"

bool UBenchmarkConfigData::Validate(const FBenchmarkSettings &S, FString &Error)
{
    auto Fail = [&Error](const TCHAR *Why) {
        Error = Why;
        return false;
    };
    if (S.Cases.IsEmpty() || S.RepeatCount < 1 || S.RepeatCount > 100000 || S.WarmupCount < 0 ||
        S.WarmupCount > 10000)
        return Fail(TEXT("Invalid case/repeat/warmup count"));
    if (S.MaxRetries < 0 || S.MaxRetries > 10 || S.MaxTokens < 1)
        return Fail(TEXT("Invalid retry/token/seed setting"));
    if (S.TotalRequestCount < 0 || S.TotalRequestCount > 100000 || S.WarmupRequestCount < 0 ||
        S.WarmupRequestCount > 10000)
        return Fail(TEXT("Invalid total request/warmup count"));
    if (S.bEnableSpeedGate && (S.bUseMock || S.SpeedProbeCount < 1 || S.SpeedProbeCount > 100 ||
                               !FMath::IsFinite(S.MinTokensPerSecond) || S.MinTokensPerSecond <= 0 ||
                               (S.WarmupRequestCount == 0 && S.WarmupCount == 0)))
        return Fail(TEXT("Speed gate requires real HTTP, warmup, probes and a positive TPS threshold"));
    const int64 MainCount =
        S.TotalRequestCount > 0 ? S.TotalRequestCount : int64(S.RepeatCount) * S.Cases.Num();
    const int64 Warmups =
        S.WarmupRequestCount > 0 ? S.WarmupRequestCount : int64(S.WarmupCount) * S.Cases.Num();
    if (MainCount + Warmups + (S.bEnableSpeedGate ? S.SpeedProbeCount : 0) > 200000)
        return Fail(TEXT("Too many scheduled requests"));
    const int64 RetrySpan = int64(S.MaxRetries) * S.RetrySeedOffset;
    const int32 SeedBases[] = {S.MainSeedBase, S.WarmupSeedBase, S.SpeedProbeSeedBase};
    for (int32 Base : SeedBases)
        if (Base < 0 || S.RetrySeedOffset <= 0 || int64(Base) + MainCount + Warmups + 100 + RetrySpan > MAX_int32)
            return Fail(TEXT("Invalid seed range"));
    const float Values[] = {S.AttemptTimeoutSeconds, S.RequestTimeoutSeconds, S.IdleTimeoutSeconds,
                            S.UIAcknowledgementTimeoutSeconds};
    for (float V : Values)
        if (!FMath::IsFinite(V) || V <= 0)
            return Fail(TEXT("Timeout must be finite and positive"));
    if (!FMath::IsFinite(S.Temperature) || S.Temperature < 0 || !FMath::IsFinite(S.RepeatPenalty) ||
        S.RepeatPenalty <= 0 || !FMath::IsFinite(S.CooldownSeconds) || S.CooldownSeconds < 0 ||
        !FMath::IsFinite(S.MockDelaySeconds) || S.MockDelaySeconds < 0)
        return Fail(TEXT("Invalid generation/delay value"));
    if (!S.bUseMock && (S.ModelID.IsEmpty() || S.ModelID == TEXT("UNSELECTED")))
        return Fail(TEXT("Set a model identifier before real requests"));
    if (!S.bUseMock && (!S.Endpoint.StartsWith(TEXT("http")) || !S.HealthURL.StartsWith(TEXT("http")) ||
                        !S.SlotsURL.StartsWith(TEXT("http"))))
        return Fail(TEXT("Endpoint, health and slots URLs are required"));
    TSet<FString> IDs;
    for (const auto &C : S.Cases)
    {
        if (C.CaseID.IsEmpty() || IDs.Contains(C.CaseID) || C.ItemID.IsEmpty() ||
            C.ItemDisplayName.IsEmpty() || C.TargetAmount <= 0)
            return Fail(TEXT("Cases need unique IDs, item names and positive amounts"));
        for (TCHAR Ch : C.ItemID)
            if (!(Ch >= 'a' && Ch <= 'z') && !(Ch >= 'A' && Ch <= 'Z') && !(Ch >= '0' && Ch <= '9') &&
                Ch != '_' && Ch != '-')
                return Fail(TEXT("ItemID must contain only ASCII letters, digits, underscore or hyphen"));
        IDs.Add(C.CaseID);
    }
    Error.Reset();
    return true;
}

TArray<FBenchmarkTask> UBenchmarkConfigData::BuildTasks(const FBenchmarkSettings &S)
{
    TArray<FBenchmarkTask> Tasks;
    if (S.Cases.IsEmpty())
        return Tasks;
    const bool Development = S.bUseMock || S.bDevelopmentRun;
    const int32 Warmups = S.WarmupRequestCount > 0 ? S.WarmupRequestCount : S.WarmupCount * S.Cases.Num();
    const int32 MainCount = S.TotalRequestCount > 0 ? S.TotalRequestCount : S.RepeatCount * S.Cases.Num();
    auto Add = [&](int32 Count, const TCHAR *Phase, bool Warmup, bool SpeedProbe) {
        for (int32 I = 0; I < Count; ++I)
        {
            const int32 RepeatIndex = I / S.Cases.Num();
            const int32 Seed = Warmup ? S.WarmupSeedBase + I
                                      : (SpeedProbe ? S.SpeedProbeSeedBase + I : S.MainSeedBase + RepeatIndex);
            Tasks.Add({S.Cases[I % S.Cases.Num()], Phase, RepeatIndex, Warmup, SpeedProbe, Seed});
        }
    };
    Add(Warmups, Development ? TEXT("Development") : TEXT("Warmup"), true, false);
    if (S.bEnableSpeedGate)
        Add(S.SpeedProbeCount, TEXT("SpeedProbe"), false, true);
    Add(MainCount, Development ? TEXT("Development") : TEXT("Measured"), false, false);
    return Tasks;
}
