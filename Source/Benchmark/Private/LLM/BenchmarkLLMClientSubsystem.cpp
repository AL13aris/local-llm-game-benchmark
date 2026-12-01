#include "LLM/BenchmarkLLMClientSubsystem.h"
#include "LLM/BenchmarkDialogueProtocol.h"
#include "HttpModule.h"
#include "Interfaces/IHttpResponse.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonSerializer.h"
#include "Misc/ScopeLock.h"

namespace
{
struct FReceiveState
{
    FCriticalSection Mutex;
    FBenchmarkSSEDecoder Decoder;
    int64 Bytes = 0;
};
} // namespace
void UBenchmarkLLMClientSubsystem::Deinitialize()
{
    Cancel();
    Super::Deinitialize();
}
void UBenchmarkLLMClientSubsystem::Cancel()
{
    ++Generation;
    ++ProbeGeneration;
    if (Active)
    {
        Active->OnProcessRequestComplete().Unbind();
        Active->CancelRequest();
        Active.Reset();
    }
    if (ProbeRequest)
    {
        ProbeRequest->OnProcessRequestComplete().Unbind();
        ProbeRequest->CancelRequest();
        ProbeRequest.Reset();
    }
    Snapshot = nullptr;
}
FBenchmarkAttemptResult UBenchmarkLLMClientSubsystem::CancelWithResult(const FString &Reason)
{
    FBenchmarkAttemptResult R = Snapshot ? Snapshot() : FBenchmarkAttemptResult();
    R.Error = Reason;
    R.EndedAt = FPlatformTime::Seconds();
    Cancel();
    return R;
}
void UBenchmarkLLMClientSubsystem::Send(const FString &ID, int32 Index, const FString &Payload,
                                        const FBenchmarkSettings &S,
                                        TFunction<void(FBenchmarkAttemptResult)> Complete)
{
    check(IsInGameThread());
    Cancel();
    const uint64 Serial = Generation;
    auto Request = FHttpModule::Get().CreateRequest();
    Active = Request;
    Request->SetURL(S.Endpoint);
    Request->SetVerb(TEXT("POST"));
    Request->SetHeader(TEXT("Content-Type"), TEXT("application/json"));
    Request->SetContentAsString(Payload);
    Request->SetTimeout(S.AttemptTimeoutSeconds);
    Request->SetDelegateThreadPolicy(EHttpRequestDelegateThreadPolicy::CompleteOnGameThread);
    auto State = MakeShared<FReceiveState, ESPMode::ThreadSafe>();
    if (S.bStream)
        Request->SetResponseBodyReceiveStreamDelegateV2(
            FHttpRequestStreamDelegateV2::CreateLambda([State](void *Data, int64 &Length) {
                const double At = FPlatformTime::Seconds();
                FScopeLock Lock(&State->Mutex);
                State->Bytes += Length;
                if (State->Bytes > 64 * 1024 * 1024)
                {
                    State->Decoder.Error = TEXT("ResponseTooLarge");
                    Length = 0;
                    return;
                }
                State->Decoder.Feed(static_cast<const uint8 *>(Data), Length, At);
            }));
    const double Started = FPlatformTime::Seconds();
    TWeakObjectPtr<UBenchmarkLLMClientSubsystem> Weak(this);
    Snapshot = [ID, Index, Payload, Started, State, Stream = S.bStream]() {
        FBenchmarkAttemptResult R;
        R.RequestID = ID;
        R.AttemptIndex = Index;
        R.Payload = Payload;
        R.SentAt = Started;
        if (Stream)
        {
            FScopeLock Lock(&State->Mutex);
            R.RawResponse = State->Decoder.Raw;
            R.Content = State->Decoder.Content;
            R.FirstContentAt = State->Decoder.FirstContentAt;
        }
        return R;
    };
    // 시작 실패와 완료 콜백 중 한 경로에서만 결과를 전달한다.
    auto Callback = MakeShared<TFunction<void(FBenchmarkAttemptResult)>>(MoveTemp(Complete));
    Request->OnProcessRequestComplete().BindLambda(
        [Weak, Serial, ID, Index, Payload, Started, State, Callback,
         Stream = S.bStream](FHttpRequestPtr, FHttpResponsePtr Response, bool Success) {
            auto *Self = Weak.Get();
            if (!Self || Self->Generation != Serial)
                return;
            Self->Active.Reset();
            Self->Snapshot = nullptr;
            ++Self->Generation;
            FBenchmarkAttemptResult R;
            R.RequestID = ID;
            R.AttemptIndex = Index;
            R.Payload = Payload;
            R.SentAt = Started;
            R.EndedAt = FPlatformTime::Seconds();
            R.bTransportSuccess = Success;
            if (Response)
                R.HttpStatus = Response->GetResponseCode();
            if (Stream)
            {
                FScopeLock Lock(&State->Mutex);
                auto &D = State->Decoder;
                D.Finish();
                R.RawResponse = D.Raw;
                R.Content = D.Content;
                R.Reasoning = D.Reasoning;
                R.FirstContentAt = D.FirstContentAt;
                R.FinishReason = D.FinishReason;
                R.Error = D.Error;
                R.PredictedTokens = D.Metrics.PredictedTokens;
                R.PredictedMs = D.Metrics.PredictedMs;
                R.PromptTokens = D.Metrics.PromptTokens;
                R.CacheTokens = D.Metrics.CacheTokens;
            }
            else if (Response)
                R.RawResponse = Response->GetContentAsString();
            if (!Success && R.Error.IsEmpty())
                R.Error = TEXT("TransportError");
            (*Callback)(MoveTemp(R));
        });
    if (!Request->ProcessRequest() && Generation == Serial)
    {
        Request->OnProcessRequestComplete().Unbind();
        Active.Reset();
        ++Generation;
        FBenchmarkAttemptResult R;
        R.RequestID = ID;
        R.AttemptIndex = Index;
        R.Payload = Payload;
        R.SentAt = Started;
        R.EndedAt = FPlatformTime::Seconds();
        R.Error = TEXT("RequestStartFailed");
        (*Callback)(MoveTemp(R));
    }
}
void UBenchmarkLLMClientSubsystem::Probe(const FString &URL, bool RequireIdle,
                                         TFunction<void(bool, FString)> Complete)
{
    if (ProbeRequest)
    {
        Complete(false, TEXT("ProbeBusy"));
        return;
    }
    const uint64 Serial = ++ProbeGeneration;
    auto Request = FHttpModule::Get().CreateRequest();
    ProbeRequest = Request;
    Request->SetURL(URL);
    Request->SetVerb(TEXT("GET"));
    Request->SetTimeout(3.f);
    Request->SetDelegateThreadPolicy(EHttpRequestDelegateThreadPolicy::CompleteOnGameThread);
    TWeakObjectPtr<UBenchmarkLLMClientSubsystem> Weak(this);
    auto Callback = MakeShared<TFunction<void(bool, FString)>>(MoveTemp(Complete));
    Request->OnProcessRequestComplete().BindLambda(
        [Weak, Serial, RequireIdle, Callback](FHttpRequestPtr, FHttpResponsePtr R, bool Success) {
            auto *Self = Weak.Get();
            if (!Self || Self->ProbeGeneration != Serial)
                return;
            Self->ProbeRequest.Reset();
            ++Self->ProbeGeneration;
            if (!Success || !R || R->GetResponseCode() != 200)
            {
                (*Callback)(false, TEXT("ProbeHTTPFailure"));
                return;
            }
            if (!RequireIdle)
            {
                TSharedPtr<FJsonObject> J;
                FString Status;
                bool Ready =
                    FJsonSerializer::Deserialize(TJsonReaderFactory<>::Create(R->GetContentAsString()), J) &&
                    J.IsValid() && J->TryGetStringField(TEXT("status"), Status) && Status == TEXT("ok");
                (*Callback)(Ready, Ready ? TEXT("") : TEXT("ServerNotReady"));
                return;
            }
            TArray<TSharedPtr<FJsonValue>> Slots;
            if (!FJsonSerializer::Deserialize(TJsonReaderFactory<>::Create(R->GetContentAsString()), Slots) ||
                Slots.IsEmpty())
            {
                (*Callback)(false, TEXT("InvalidSlotsResponse"));
                return;
            }
            for (const auto &Slot : Slots)
            {
                bool Busy = true;
                if (Slot->Type != EJson::Object ||
                    !Slot->AsObject()->TryGetBoolField(TEXT("is_processing"), Busy) || Busy)
                {
                    (*Callback)(false, TEXT("ServerBusyOrUnknown"));
                    return;
                }
            }
            (*Callback)(true, TEXT(""));
        });
    if (!Request->ProcessRequest() && ProbeGeneration == Serial)
    {
        Request->OnProcessRequestComplete().Unbind();
        ProbeRequest.Reset();
        ++ProbeGeneration;
        (*Callback)(false, TEXT("ProbeStartFailed"));
    }
}
