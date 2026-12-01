#pragma once
#include "CoreMinimal.h"
#include "BenchmarkTypes.h"
#include "Dom/JsonObject.h"

class FBenchmarkDialogueProtocol
{
  public:
    static FString BuildPayload(const FBenchmarkDialogueCase &Case, const FBenchmarkSettings &Settings, int32 Seed);
    static FString BuildGrammar(const FBenchmarkDialogueCase &Case);
    static FString Fallback(const FBenchmarkDialogueCase &Case);
    static bool Parse(FBenchmarkAttemptResult &Result, const FBenchmarkDialogueCase &Expected,
                      FString &Dialogue);
    static void ReadTimings(const TSharedPtr<FJsonObject> &Json, FBenchmarkAttemptResult &Result);
    static FString Serialize(const TSharedRef<FJsonObject> &Json);
};

// 버퍼는 HTTP 수신 스레드에서만 쓰고 완료 시 mutex 아래에서 결과를 읽는다.
class FBenchmarkSSEDecoder
{
  public:
    void Feed(const uint8 *Data, int64 Size, double ReceivedAt);
    void Finish();
    FString Raw, Content, Reasoning, FinishReason, Error;
    double FirstContentAt = -1;
    bool bDone = false;
    FBenchmarkAttemptResult Metrics;

  private:
    TArray<uint8> Pending;
    FString Event;
    void ProcessLine(const FString &Line, double ReceivedAt);
    void ProcessEvent(double ReceivedAt);
};
