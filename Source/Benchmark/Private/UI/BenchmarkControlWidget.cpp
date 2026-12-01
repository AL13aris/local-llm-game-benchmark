#include "UI/BenchmarkControlWidget.h"
#include "Runner/BenchmarkRunnerSubsystem.h"
#include "Blueprint/WidgetTree.h"
#include "Components/VerticalBox.h"
#include "Components/Border.h"
#include "Components/Button.h"
#include "Components/TextBlock.h"
#include "Components/EditableTextBox.h"
#include "Components/CheckBox.h"

TSharedRef<SWidget> UBenchmarkControlWidget::RebuildWidget()
{
    if (!WidgetTree)
        WidgetTree = NewObject<UWidgetTree>(this);
    if (!WidgetTree->RootWidget)
    {
        auto *Panel = WidgetTree->ConstructWidget<UBorder>();
        Panel->SetPadding(FMargin(22));
        Panel->SetBrushColor(FLinearColor(0.025f, 0.035f, 0.06f, 0.94f));
        auto *Box = WidgetTree->ConstructWidget<UVerticalBox>();
        Panel->SetContent(Box);
        WidgetTree->RootWidget = Panel;
        auto Label = [this, Box](const TCHAR *Text) {
            auto *T = WidgetTree->ConstructWidget<UTextBlock>();
            T->SetText(FText::FromString(Text));
            T->SetAutoWrapText(true);
            auto Font = T->GetFont();
            Font.Size = 16;
            T->SetFont(Font);
            T->SetWrappingPolicy(ETextWrappingPolicy::AllowPerCharacterWrapping);
            Box->AddChildToVerticalBox(T);
            return T;
        };
        Label(TEXT("퀘스트 대사 벤치마크"));
        Label(TEXT("기본 설정은 개발용입니다. 상세 조건: Config/BenchmarkExample.json"));
        Label(TEXT("Endpoint"));
        EndpointText = WidgetTree->ConstructWidget<UEditableTextBox>();
        Box->AddChildToVerticalBox(EndpointText);
        Label(TEXT("Model identifier (user supplied)"));
        ModelText = WidgetTree->ConstructWidget<UEditableTextBox>();
        Box->AddChildToVerticalBox(ModelText);
        Label(TEXT("Total main requests (excludes warmup / speed probes)"));
        RepeatText = WidgetTree->ConstructWidget<UEditableTextBox>();
        Box->AddChildToVerticalBox(RepeatText);
        EndpointText->SetForegroundColor(FLinearColor::Black);
        ModelText->SetForegroundColor(FLinearColor::Black);
        RepeatText->SetForegroundColor(FLinearColor::Black);
        MockCheck = WidgetTree->ConstructWidget<UCheckBox>();
        auto *ML = WidgetTree->ConstructWidget<UTextBlock>();
        ML->SetText(FText::FromString(TEXT("Mock response - development only")));
        MockCheck->SetContent(ML);
        Box->AddChildToVerticalBox(MockCheck);
        StreamCheck = WidgetTree->ConstructWidget<UCheckBox>();
        auto *SL = WidgetTree->ConstructWidget<UTextBlock>();
        SL->SetText(FText::FromString(TEXT("Streaming / client TTFT")));
        StreamCheck->SetContent(SL);
        Box->AddChildToVerticalBox(StreamCheck);
        auto Button = [this, Box](const TCHAR *Text) {
            auto *B = WidgetTree->ConstructWidget<UButton>();
            auto *T = WidgetTree->ConstructWidget<UTextBlock>();
            T->SetText(FText::FromString(Text));
            T->SetColorAndOpacity(FSlateColor(FLinearColor::Black));
            B->SetContent(T);
            Box->AddChildToVerticalBox(B);
            return B;
        };
        Button(TEXT("Run"))->OnClicked.AddDynamic(this, &UBenchmarkControlWidget::StartClicked);
        Button(TEXT("Stop"))->OnClicked.AddDynamic(this, &UBenchmarkControlWidget::StopClicked);
        StatusText = Label(TEXT("Ready"));
        DialogueText = Label(TEXT("Generated dialogue appears here."));
    }
    EndpointText->SetText(FText::FromString(Settings.Endpoint));
    ModelText->SetText(FText::FromString(Settings.ModelID));
    RepeatText->SetText(FText::AsNumber(Settings.TotalRequestCount > 0
                                            ? Settings.TotalRequestCount
                                            : Settings.RepeatCount * Settings.Cases.Num()));
    MockCheck->SetIsChecked(Settings.bUseMock);
    StreamCheck->SetIsChecked(Settings.bStream);
    return Super::RebuildWidget();
}
void UBenchmarkControlWidget::Setup(UBenchmarkRunnerSubsystem *R, const FBenchmarkSettings &S)
{
    Runner = R;
    Settings = S;
}
void UBenchmarkControlWidget::StartClicked()
{
    if (!Runner || Runner->IsRunning())
        return;
    Settings.Endpoint = EndpointText->GetText().ToString().TrimStartAndEnd();
    Settings.ModelID = ModelText->GetText().ToString().TrimStartAndEnd();
    Settings.TotalRequestCount = FCString::Atoi(*RepeatText->GetText().ToString());
    if (Settings.TotalRequestCount < 1)
    {
        ShowStatus(TEXT("Total main requests must be positive"));
        return;
    }
    Settings.bUseMock = MockCheck->IsChecked();
    Settings.bStream = StreamCheck->IsChecked();
    // 주소 변경 시 같은 서버의 준비/슬롯 경로를 사용한다.
    int32 Scheme = Settings.Endpoint.Find(TEXT("://"));
    int32 Slash =
        Settings.Endpoint.Find(TEXT("/"), ESearchCase::CaseSensitive, ESearchDir::FromStart, Scheme + 3);
    FString Base = Slash == INDEX_NONE ? Settings.Endpoint : Settings.Endpoint.Left(Slash);
    Settings.HealthURL = Base + TEXT("/health");
    Settings.SlotsURL = Base + TEXT("/slots");
    Runner->Start(Settings, true);
}
void UBenchmarkControlWidget::StopClicked()
{
    if (Runner)
        Runner->CancelRun();
}
void UBenchmarkControlWidget::ShowStatus(const FString &Text)
{
    if (StatusText)
        StatusText->SetText(FText::FromString(Text));
}
void UBenchmarkControlWidget::ShowDialogue(const FString &ID, const FString &Text)
{
    if (DialogueText && IsInViewport())
    {
        DialogueText->SetText(FText::FromString(Text));
        if (Runner)
            Runner->NotifyPresented(ID, FPlatformTime::Seconds());
    }
}
