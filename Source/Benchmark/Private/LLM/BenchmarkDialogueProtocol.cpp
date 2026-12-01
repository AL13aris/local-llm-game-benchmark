#include "LLM/BenchmarkDialogueProtocol.h"
#include "Serialization/JsonReader.h"
#include "Serialization/JsonSerializer.h"

FString FBenchmarkDialogueProtocol::Serialize(const TSharedRef<FJsonObject> &Json)
{
    FString Out;
    auto Writer = TJsonWriterFactory<TCHAR, TCondensedJsonPrintPolicy<TCHAR>>::Create(&Out);
    FJsonSerializer::Serialize(Json, Writer);
    return Out;
}

FString FBenchmarkDialogueProtocol::BuildGrammar(const FBenchmarkDialogueCase &C)
{
    return FString::Printf(
        TEXT("root ::= \"{\" ws \"\\\"quest_type\\\":\\\"%s\\\",\" ws \"\\\"quest_text\\\":\" ws string "
             "\",\" ws \"\\\"target_item_id\\\":\\\"%s\\\",\" ws \"\\\"target_amount\\\":%d\" ws \"}\" "
             "ws\nstring ::= \"\\\"\" [가-힣ㄱ-ㅎㅏ-ㅣ,.!?~· ]{10,120} \"\\\"\"\nws ::= [ \\t\\n]{0,3}\n"),
        C.QuestType == EBenchmarkQuestType::Fetch ? TEXT("fetch") : TEXT("sell"), *C.ItemID, C.TargetAmount);
}

FString FBenchmarkDialogueProtocol::BuildPayload(const FBenchmarkDialogueCase &C, const FBenchmarkSettings &S, int32 Seed)
{
    auto Root = MakeShared<FJsonObject>();
    TArray<TSharedPtr<FJsonValue>> Messages;
    auto Add = [&Messages](const FString &Role, const FString &Text) {
        auto M = MakeShared<FJsonObject>();
        M->SetStringField(TEXT("role"), Role);
        M->SetStringField(TEXT("content"), Text);
        Messages.Add(MakeShared<FJsonValueObject>(M));
    };
    Add(TEXT("system"), FString::Printf(TEXT("당신은 항구 상인 '%s'입니다. 성격: %s. 설명문이 아니라 "
                                             "손님에게 말하는 실제 대사를 만드십시오."),
                                        *C.MerchantID, *C.Personality));
    Add(TEXT("user"), FString::Printf(TEXT("가게에서 '%s'이(가) %s. 자연스러운 한국어 구어체 대사를 한 마디 "
                                           "만드십시오. 수량 숫자나 목록, 다른 언어를 넣지 마십시오.\n%s"),
                                      *C.ItemDisplayName,
                                      C.QuestType == EBenchmarkQuestType::Fetch
                                          ? TEXT("부족하여 손님이 구해다 주기를 바랍니다")
                                          : TEXT("많이 쌓여 손님에게 팔고 싶습니다"),
                                      *C.ExtraContext));
    Root->SetArrayField(TEXT("messages"), Messages);
    Root->SetStringField(TEXT("grammar"), BuildGrammar(C));
    Root->SetNumberField(TEXT("temperature"), S.Temperature);
    Root->SetNumberField(TEXT("max_tokens"), S.MaxTokens);
    Root->SetNumberField(TEXT("repeat_penalty"), S.RepeatPenalty);
    Root->SetNumberField(TEXT("seed"), Seed);
    Root->SetBoolField(TEXT("stream"), S.bStream);
    Root->SetBoolField(TEXT("cache_prompt"), S.bCachePrompt);
    if (S.bStream)
    {
        auto Options = MakeShared<FJsonObject>();
        Options->SetBoolField(TEXT("include_usage"), true);
        Root->SetObjectField(TEXT("stream_options"), Options);
    }
    return Serialize(Root);
}

FString FBenchmarkDialogueProtocol::Fallback(const FBenchmarkDialogueCase &C)
{
    return C.QuestType == EBenchmarkQuestType::Fetch
               ? FString::Printf(TEXT("요즘 %s 물량이 부족해서 말이야, 좀 구해다 줄 수 있겠나?"),
                                 *C.ItemDisplayName)
               : FString::Printf(TEXT("%s 재고가 많이 쌓였는데, 좀 사가지 않겠나?"), *C.ItemDisplayName);
}

void FBenchmarkDialogueProtocol::ReadTimings(const TSharedPtr<FJsonObject> &J, FBenchmarkAttemptResult &R)
{
    const TSharedPtr<FJsonObject> *T = nullptr;
    if (J->TryGetObjectField(TEXT("timings"), T))
    {
        (*T)->TryGetNumberField(TEXT("predicted_n"), R.PredictedTokens);
        (*T)->TryGetNumberField(TEXT("predicted_ms"), R.PredictedMs);
        (*T)->TryGetNumberField(TEXT("prompt_n"), R.PromptTokens);
        (*T)->TryGetNumberField(TEXT("cache_n"), R.CacheTokens);
    }
}

bool FBenchmarkDialogueProtocol::Parse(FBenchmarkAttemptResult &R, const FBenchmarkDialogueCase &C,
                                       FString &Dialogue)
{
    if (!R.Error.IsEmpty())
        return false;
    if (!R.bTransportSuccess)
    {
        R.Error = TEXT("TransportError");
        return false;
    }
    if (R.HttpStatus < 200 || R.HttpStatus >= 300)
    {
        R.Error = TEXT("HttpStatusError");
        return false;
    }
    if (R.Content.IsEmpty())
    {
        TSharedPtr<FJsonObject> J;
        if (!FJsonSerializer::Deserialize(TJsonReaderFactory<>::Create(R.RawResponse), J) || !J.IsValid())
        {
            R.Error = TEXT("InvalidEnvelope");
            return false;
        }
        ReadTimings(J, R);
        const TArray<TSharedPtr<FJsonValue>> *Choices = nullptr;
        if (!J->TryGetArrayField(TEXT("choices"), Choices) || Choices->IsEmpty() ||
            (*Choices)[0]->Type != EJson::Object)
        {
            R.Error = TEXT("MissingChoice");
            return false;
        }
        auto Choice = (*Choices)[0]->AsObject();
        Choice->TryGetStringField(TEXT("finish_reason"), R.FinishReason);
        const TSharedPtr<FJsonObject> *Message = nullptr;
        if (!Choice->TryGetObjectField(TEXT("message"), Message) ||
            !(*Message)->TryGetStringField(TEXT("content"), R.Content))
        {
            R.Error = TEXT("MissingContent");
            return false;
        }
    }
    if (R.FinishReason != TEXT("stop"))
    {
        R.Error = R.FinishReason == TEXT("length") ? TEXT("Truncated") : TEXT("UnexpectedFinishReason");
        return false;
    }
    TSharedPtr<FJsonObject> J;
    if (!FJsonSerializer::Deserialize(TJsonReaderFactory<>::Create(R.Content), J) || !J.IsValid())
    {
        R.Error = TEXT("InvalidDialogueJson");
        return false;
    }
    FString Type, Item;
    double Amount = 0;
    if (!J->TryGetStringField(TEXT("quest_text"), Dialogue) || Dialogue.TrimStartAndEnd().IsEmpty())
    {
        R.Error = TEXT("EmptyDialogue");
        return false;
    }
    if (!J->TryGetStringField(TEXT("quest_type"), Type) ||
        !J->TryGetStringField(TEXT("target_item_id"), Item) ||
        !J->TryGetNumberField(TEXT("target_amount"), Amount) || Item != C.ItemID ||
        Amount != C.TargetAmount ||
        Type != (C.QuestType == EBenchmarkQuestType::Fetch ? TEXT("fetch") : TEXT("sell")))
    {
        R.Error = TEXT("MismatchedQuestFields");
        return false;
    }
    R.bProtocolValid = true;
    return true;
}

void FBenchmarkSSEDecoder::Feed(const uint8 *Data, int64 Size, double ReceivedAt)
{
    // 줄 구분자를 찾기 전 UTF-8을 변환하지 않아 멀티바이트 분할을 보존한다.
    Pending.Append(Data, Size);
    int32 Newline;
    while ((Newline = Pending.IndexOfByKey(uint8('\n'))) != INDEX_NONE)
    {
        FUTF8ToTCHAR Text(reinterpret_cast<const ANSICHAR *>(Pending.GetData()), Newline);
        FString Line(Text.Length(), Text.Get());
        Raw += Line + TEXT("\n");
        Line.RemoveFromEnd(TEXT("\r"));
        Pending.RemoveAt(0, Newline + 1, EAllowShrinking::No);
        ProcessLine(Line, ReceivedAt);
    }
}
void FBenchmarkSSEDecoder::ProcessLine(const FString &Line, double At)
{
    if (Line.IsEmpty())
    {
        ProcessEvent(At);
        return;
    }
    if (Line.StartsWith(TEXT("data:")))
    {
        if (!Event.IsEmpty())
            Event += TEXT("\n");
        Event += Line.Mid(5).TrimStart();
    }
}
void FBenchmarkSSEDecoder::ProcessEvent(double At)
{
    FString Data = MoveTemp(Event);
    Event.Reset();
    if (Data.IsEmpty())
        return;
    if (Data == TEXT("[DONE]"))
    {
        bDone = true;
        return;
    }
    TSharedPtr<FJsonObject> J;
    if (!FJsonSerializer::Deserialize(TJsonReaderFactory<>::Create(Data), J) || !J.IsValid())
    {
        Error = TEXT("InvalidSSEJson");
        return;
    }
    if (J->HasField(TEXT("error")))
    {
        Error = TEXT("ServerStreamError");
        return;
    }
    FBenchmarkDialogueProtocol::ReadTimings(J, Metrics);
    const TArray<TSharedPtr<FJsonValue>> *Choices = nullptr;
    if (!J->TryGetArrayField(TEXT("choices"), Choices) || Choices->IsEmpty())
        return;
    if ((*Choices)[0]->Type != EJson::Object)
    {
        Error = TEXT("InvalidSSEChoice");
        return;
    }
    auto C = (*Choices)[0]->AsObject();
    C->TryGetStringField(TEXT("finish_reason"), FinishReason);
    const TSharedPtr<FJsonObject> *Delta = nullptr;
    if (C->TryGetObjectField(TEXT("delta"), Delta))
    {
        FString Part, Thought;
        (*Delta)->TryGetStringField(TEXT("content"), Part);
        (*Delta)->TryGetStringField(TEXT("reasoning_content"), Thought);
        if (Thought.IsEmpty())
            (*Delta)->TryGetStringField(TEXT("reasoning"), Thought);
        if (FirstContentAt < 0 && (!Part.IsEmpty() || !Thought.IsEmpty()))
            FirstContentAt = At;
        Content += Part;
        Reasoning += Thought;
    }
}
void FBenchmarkSSEDecoder::Finish()
{
    if (!Pending.IsEmpty())
    {
        FUTF8ToTCHAR Text(reinterpret_cast<const ANSICHAR *>(Pending.GetData()), Pending.Num());
        Raw += FString(Text.Length(), Text.Get());
    }
    if (!bDone && Error.IsEmpty())
        Error = TEXT("IncompleteStream");
}
