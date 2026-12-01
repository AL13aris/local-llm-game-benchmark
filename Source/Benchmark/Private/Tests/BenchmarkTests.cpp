#include "Misc/AutomationTest.h"
#include "BenchmarkConfigData.h"
#include "LLM/BenchmarkDialogueProtocol.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonSerializer.h"

#if WITH_DEV_AUTOMATION_TESTS
IMPLEMENT_SIMPLE_AUTOMATION_TEST(FBenchmarkScheduleTest, "Benchmark.Experiment.RequestBudget",
                                 EAutomationTestFlags::EditorContext | EAutomationTestFlags::EngineFilter)
bool FBenchmarkScheduleTest::RunTest(const FString &)
{
    FBenchmarkSettings S;
    S.bUseMock = false;
    S.ModelID = TEXT("TEST_NOT_A_MODEL");
    auto Second = S.Cases[0];
    Second.CaseID = TEXT("second");
    S.Cases.Add(Second);
    S.TotalRequestCount = 100;
    S.RepeatCount = 100; // Must not accidentally produce 200 main requests.
    S.WarmupRequestCount = 3;
    S.bEnableSpeedGate = true;
    S.SpeedProbeCount = 3;
    FString Error;
    TestTrue(TEXT("Configured speed gate is valid"), UBenchmarkConfigData::Validate(S, Error));
    const auto Tasks = UBenchmarkConfigData::BuildTasks(S);
    TestEqual(TEXT("3 warmups + 3 probes + exactly 100 main requests"), Tasks.Num(), 106);
    int32 Main = 0, Warmup = 0, Probe = 0, FirstCase = 0;
    for (int32 I = 0; I < Tasks.Num(); ++I)
    {
        const auto &Task = Tasks[I];
        if (Task.bWarmup)
        {
            ++Warmup;
            TestTrue(TEXT("Warmup comes first"), I < 3);
        }
        else if (Task.bSpeedProbe)
        {
            ++Probe;
            TestTrue(TEXT("Probes follow warmup"), I >= 3 && I < 6);
        }
        else
        {
            ++Main;
            if (Task.Case.CaseID == S.Cases[0].CaseID)
                ++FirstCase;
        }
    }
    TestEqual(TEXT("Warmup total, not per case"), Warmup, 3);
    TestEqual(TEXT("Probe total, not per case"), Probe, 3);
    TestEqual(TEXT("Main request budget"), Main, 100);
    TestEqual(TEXT("Balanced input cases"), FirstCase, 50);
    S.WarmupRequestCount = 0;
    TestFalse(TEXT("Speed gate without warmup rejected"), UBenchmarkConfigData::Validate(S, Error));
    S.WarmupRequestCount = 3;
    S.bUseMock = true;
    TestFalse(TEXT("Mock cannot establish speed eligibility"), UBenchmarkConfigData::Validate(S, Error));
    S.bUseMock = false;
    S.MinTokensPerSecond = 0;
    TestFalse(TEXT("Invalid threshold rejected"), UBenchmarkConfigData::Validate(S, Error));
    return true;
}
IMPLEMENT_SIMPLE_AUTOMATION_TEST(FBenchmarkConfigTest, "Benchmark.Config.Validation",
                                 EAutomationTestFlags::EditorContext | EAutomationTestFlags::EngineFilter)
bool FBenchmarkConfigTest::RunTest(const FString &)
{
    FBenchmarkSettings S;
    FString E;
    TestTrue(TEXT("Mock works without model selection"), UBenchmarkConfigData::Validate(S, E));
    S.bUseMock = false;
    TestFalse(TEXT("Real mode needs model identity"), UBenchmarkConfigData::Validate(S, E));
    S.bUseMock = true;
    S.Cases[0].ItemID = TEXT("bad\"id");
    TestFalse(TEXT("Grammar injection rejected"), UBenchmarkConfigData::Validate(S, E));
    S.Cases[0].ItemID = TEXT("Cloth");
    const auto Duplicate = S.Cases[0];
    S.Cases.Add(Duplicate);
    TestFalse(TEXT("Duplicate cases rejected"), UBenchmarkConfigData::Validate(S, E));
    return true;
}
IMPLEMENT_SIMPLE_AUTOMATION_TEST(FBenchmarkProtocolTest, "Benchmark.Protocol.Validation",
                                 EAutomationTestFlags::EditorContext | EAutomationTestFlags::EngineFilter)
bool FBenchmarkProtocolTest::RunTest(const FString &)
{
    FBenchmarkDialogueCase C;
    FBenchmarkAttemptResult R;
    R.bTransportSuccess = true;
    R.HttpStatus = 200;
    R.FinishReason = TEXT("stop");
    R.Content = TEXT("{\"quest_type\":\"fetch\",\"quest_text\":\"옷감 좀 구해다 "
                     "주겠나?\",\"target_item_id\":\"Cloth\",\"target_amount\":5}");
    FString D;
    TestTrue(TEXT("Valid quest"), FBenchmarkDialogueProtocol::Parse(R, C, D));
    auto M = R;
    M.Error.Reset();
    M.Content = M.Content.Replace(TEXT("\"target_amount\":5"), TEXT("\"target_amount\":6"));
    TestFalse(TEXT("Fixed field mismatch rejected"), FBenchmarkDialogueProtocol::Parse(M, C, D));
    auto T = R;
    T.FinishReason = TEXT("length");
    TestFalse(TEXT("Truncated output rejected"), FBenchmarkDialogueProtocol::Parse(T, C, D));
    auto H = R;
    H.HttpStatus = 503;
    TestFalse(TEXT("HTTP failure never success"), FBenchmarkDialogueProtocol::Parse(H, C, D));
    auto Empty = R;
    Empty.Content = TEXT("{\"quest_text\":\"   \"}");
    TestFalse(TEXT("Whitespace rejected"), FBenchmarkDialogueProtocol::Parse(Empty, C, D));
    FBenchmarkSettings S;
    TSharedPtr<FJsonObject> J;
    TestTrue(TEXT("Payload JSON parses"),
             FJsonSerializer::Deserialize(
                 TJsonReaderFactory<>::Create(FBenchmarkDialogueProtocol::BuildPayload(C, S, S.MainSeedBase)), J));
    TestEqual(TEXT("Explicit seed"), J->GetIntegerField(TEXT("seed")), S.MainSeedBase);
    return true;
}
IMPLEMENT_SIMPLE_AUTOMATION_TEST(FBenchmarkStreamTest, "Benchmark.Protocol.FragmentedSSE",
                                 EAutomationTestFlags::EditorContext | EAutomationTestFlags::EngineFilter)
bool FBenchmarkStreamTest::RunTest(const FString &)
{
    FBenchmarkSSEDecoder D;
    const FString Metadata =
        TEXT("data: {\"choices\":[{\"delta\":{\"role\":\"assistant\",\"content\":\"\"}}]}\r\n\r\n");
    FTCHARToUTF8 M(*Metadata);
    D.Feed(reinterpret_cast<const uint8 *>(M.Get()), M.Length(), 1.0);
    TestTrue(TEXT("Metadata not first token"), D.FirstContentAt < 0);
    const FString Stream = TEXT("data: {\"choices\":[{\"delta\":{\"content\":\"한글\"}}]}\n\ndata: "
                                "{\"choices\":[{\"delta\":{},\"finish_reason\":\"stop\"}],\"timings\":{"
                                "\"predicted_n\":2,\"predicted_ms\":100}}\n\ndata: [DONE]\n\n");
    FTCHARToUTF8 Bytes(*Stream);
    for (int32 I = 0; I < Bytes.Length(); ++I)
        D.Feed(reinterpret_cast<const uint8 *>(Bytes.Get()) + I, 1, 2.0);
    D.Finish();
    TestEqual(TEXT("Split UTF8 preserved"), D.Content, FString(TEXT("한글")));
    TestEqual(TEXT("First content timestamp"), D.FirstContentAt, 2.0);
    TestTrue(TEXT("Done marker"), D.bDone);
    TestTrue(TEXT("No stream error"), D.Error.IsEmpty());
    TestEqual(TEXT("Server tokens"), D.Metrics.PredictedTokens, 2.0);
    FBenchmarkSSEDecoder Incomplete;
    Incomplete.Feed(reinterpret_cast<const uint8 *>(M.Get()), M.Length(), 1.0);
    Incomplete.Finish();
    TestEqual(TEXT("Disconnect detected"), Incomplete.Error, FString(TEXT("IncompleteStream")));
    return true;
}
#endif
