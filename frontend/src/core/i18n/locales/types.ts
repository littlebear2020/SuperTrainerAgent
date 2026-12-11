import type { LucideIcon } from "lucide-react";

import type { AgentNewChatGuideId } from "@/core/agents/new-chat";

interface AgentNewChatCaseCopy {
  id: string;
  title: string;
  description: string;
  prompt: string;
}

interface AgentNewChatGuideCopy {
  displayName: string;
  title: string;
  description: string;
  cases: [
    AgentNewChatCaseCopy,
    AgentNewChatCaseCopy,
    AgentNewChatCaseCopy,
    AgentNewChatCaseCopy,
  ];
  tips: [string, string, string];
}

export interface Translations {
  // Locale meta
  locale: {
    localName: string;
  };

  // Common
  common: {
    settings: string;
    delete: string;
    edit: string;
    rename: string;
    openInNewWindow: string;
    close: string;
    more: string;
    loadMore: string;
    download: string;
    thinking: string;
    artifacts: string;
    public: string;
    custom: string;
    /** OBS-1 (2026-10-07): read-only legacy-skill tab label. */
    legacy: string;
    notAvailableInDemoMode: string;
    loading: string;
    lastUpdated: string;
    cancel: string;
    save: string;
    install: string;
    create: string;
    import: string;
    export: string;
    exportAsMarkdown: string;
    exportAsJSON: string;
    exportSuccess: string;
    previewNotSupported: string;
  };

  home: {
    enterWorkspace: string;
  };

  // Welcome
  welcome: {
    greeting: string;
    description: string;
    createYourOwnSkill: string;
    createYourOwnSkillDescription: string;
  };

  // Clipboard
  clipboard: {
    copyToClipboard: string;
    copiedToClipboard: string;
    linkCopied: string;
    /** DEF-4（2026-10-07）：复制会话链接菜单项（与发布灵感库的「分享」消歧）。 */
    copyLink: string;
    /** PR-2 4.5：工具详情面板复制失败反馈。 */
    failedToCopy: string;
  };

  artifactEditing: {
    unsaved: string;
    saving: string;
    saved: string;
    exit: string;
    discard: string;
    discardChanges: string;
    conflict: string;
    conflictShort: string;
    runInProgress: string;
    saveFailed: string;
  };
  writeFileRef: {
    pending: string;
    notFound: string;
    loadFullHistory: string;
    retry: string;
    invalid: string;
    failed: string;
    failedWithReason: (reason: string) => string;
    invalidTitle: string;
    refetchFailed: string;
  };

  // Input Box
  inputBox: {
    placeholder: string;
    createSkillPrompt: string;
    addAttachments: string;
    mode: string;
    flashMode: string;
    flashModeDescription: string;
    standardMode: string;
    standardModeDescription: string;
    ultraMode: string;
    ultraModeDescription: string;
    searchModels: string;
    defaultModelBadge: string;
    surpriseMe: string;
    surpriseMePrompt: string;
    polish: string;
    polishing: string;
    polishEmpty: string;
    polishFailed: string;
    modelsLoadFailed: string;
    retry: string;
    modelDelistedToast: string;
    suggestions: {
      suggestion: string;
      prompt: string;
      icon: LucideIcon;
    }[];
    suggestionsCreate: (
      | {
          suggestion: string;
          prompt: string;
          icon: LucideIcon;
        }
      | {
          type: "separator";
        }
    )[];
  };

  // Sidebar
  sidebar: {
    recentChats: string;
    newChat: string;
    dashboard: string;
    chats: string;
    demoChats: string;
    agents: string;
    gallery: string;
    voiceTwin: string;
    writer: string;
    videoGen: string;
    /** Asset center (/workspace/assets, Phase 3.5 2026-09-11). */
    assets: string;
    mySpace: string;
    myWorks: string;
    myAssets: string;
    roleAdmin: string;
    roleUser: string;
    /** Regular user: their own usage. Admin: the platform-wide console. */
    consoleSelf: string;
    consoleAdmin: string;
  };

  // Operations console
  console: {
    titleAdmin: string;
    subtitleAdmin: string;
    totalRuns: string;
    activeRuns: string;
    totalTokens: string;
    tokensHint: string;
    costUnpriced: string;
    /** What the spend figure does and does not include. */
    /** From which date per-model attribution exists at all. */
    overThreshold: string;
    totalCostAll: string;
    totalCostLegacy: string;
    costAllUnavailable: string;
    costBreakdownLlm: string;
    costBreakdownMedia: string;
    unpricedCard: string;
    unpricedCardHint: string;
    unpricedCardZero: string;
    unpricedCardUnknown: string;
    currencyUnknown: string;
    overviewGoAllTimeRuns: string;
    overviewFailedActionHint: string;
    overviewHighTokenActionHint: string;
    overviewUnpricedAction: string;
    usersTableTitle: string;
    usersTableSubtitle: string;
    usersTableColRole: string;
    usersTableEmpty: string;
    usersPickerError: string;
    runsPanelFailed: string;
    runsPanelThreshold: string;
    tabOverview: string;
    tabRuns: string;
    tabCost: string;
    tabPricing: string;
    // 模型渠道 / 能力配置（model-config 批次 1a）
    tabChannels: string;
    tabCapabilities: string;
    // 「模型」页与「高级配置」（easy-setup 批次）
    tabModels: string;
    tabAdvanced: string;
    mcActions: string;
    mcAddCredential: string;
    mcAddCredentialFor: (channel: string) => string;
    mcAdvancedJson: string;
    mcAdvancedJsonHint: string;
    mcAdvancedJsonInvalid: string;
    mcAdvancedJsonDeclared: (keys: string) => string;
    mcAdvancedJsonSecret: (keys: string) => string;
    mcAuditActor: string;
    mcAuditEmpty: string;
    mcAuditTitle: string;
    mcAuthBearer: string;
    mcAuthHeader: string;
    mcAuthHeaderName: string;
    mcAuthNone: string;
    mcAuthRaw: string;
    mcAuthStyle: string;
    mcBaseUrl: string;
    mcBindingName: string;
    mcBindingNameHint: string;
    mcCancel: string;
    mcCapabilitiesSubtitle: string;
    mcCapabilitiesTitle: string;
    mcCapabilityUnavailable: string;
    mcChannel: string;
    mcChannelDisabled: string;
    mcChannelsSubtitle: string;
    mcChannelsTitle: string;
    mcComboUnavailable: string;
    mcCredentialActivate: string;
    mcCredentialDeleteConfirm: string;
    mcCredentialEnvVar: string;
    mcCredentialEnvVarHint: string;
    mcCredentialLabel: string;
    mcCredentialSecret: string;
    mcCredentialSource: string;
    mcCredentials: string;
    mcDeleteCredential: string;
    mcEdit: string;
    mcEnableFailedKeptDisabled: (error: string) => string;
    mcEnabled: string;
    mcFallback: string;
    mcFallbackHint: string;
    mcFallbackNone: string;
    mcFallbackTargetInactive: string;
    mcFieldDefault: string;
    mcHiddenFromUsers: string;
    mcMasterKeyMissing: string;
    mcMaterializeWarnings: (count: number) => string;
    mcMediaRestartPending: string;
    mcMoveDown: string;
    mcMoveUp: string;
    mcName: string;
    mcNewBinding: string;
    mcNewChannel: string;
    mcNoBindings: string;
    mcNoChannels: string;
    mcOpenCapabilities: string;
    mcParams: string;
    mcPreset: string;
    mcPresetAny: string;
    mcPriority: string;
    mcProbe: string;
    mcProbeConnect: string;
    mcProbeCost: (cost: string) => string;
    mcProbeErrorKeptDisabled: (error: string) => string;
    mcProbeFailed: (error: string) => string;
    mcProbeFirst: string;
    /** 工具类能力没有不出钱的只读端点：「保存后探活」是一次最小的真实调用。 */
    mcProbeFirstPaid: string;
    mcProbeFirstFailed: (error: string) => string;
    mcProbeGenerate: string;
    mcProbePassed: string;
    mcProbeStatusFail: string;
    mcProbeStatusPass: string;
    mcProbeStatusUnverified: string;
    mcProtocolFamily: string;
    mcRegistryError: string;
    mcRegistryErrorDetail: (error: string) => string;
    mcRegistryLive: string;
    mcRegistryStale: string;
    mcRestartRequired: string;
    mcSave: string;
    mcSaveError: string;
    mcSaved: string;
    mcSecretNeverShown: string;
    mcSeedFromYaml: string;
    mcSeedWarnings: (count: number) => string;
    mcSetActive: string;
    mcSetSystemDefault: string;
    mcSkillExports: string;
    mcSortOrder: string;
    mcSourceDegraded: string;
    mcSourceEncrypted: string;
    mcSourceEnv: string;
    mcSourceYamlNotice: string;
    mcSystemDefault: string;
    mcUnavailable: string;
    mcUnpriced: string;
    mcUnpricedWarning: (count: number) => string;
    mcUpstreamModel: string;
    mcUpstreamVoiceHint: string;
    mcVersionConflict: string;
    mcVisibleToUsers: string;
    // 「模型」页（账号卡片 + 模型行）
    mmAccountActive: string;
    mmAccountDisabled: string;
    mmAddDisabledHint: string;
    mmAddModel: string;
    mmBadgeDisabled: string;
    mmChangeEndpoint: string;
    mmCollapse: string;
    mmDisable: string;
    mmDisableAccount: string;
    mmEmptyHint: string;
    mmEmptyTitle: string;
    mmEnable: string;
    mmEnableAccount: string;
    mmExpand: string;
    mmGoOrder: string;
    mmGoPricing: string;
    mmKeyEnv: (name: string) => string;
    mmKeyMasked: (last4: string) => string;
    mmKeyMissing: string;
    mmList: string;
    mmNoEndpoint: string;
    mmNoKeyNeeded: string;
    mmNoModels: string;
    mmProbeByModel: string;
    mmProbeOk: (durationMs: number, time: string) => string;
    mmProbeSummary: (passed: number, failed: number) => string;
    mmProbeUnverified: string;
    mmRank: (rank: number) => string;
    mmRankNotCalled: string;
    mmReplaceKey: string;
    mmReprobe: string;
    mmRestartRequired: string;
    mmSetDefault: string;
    mmSetDefaultConfirm: (current: string, next: string) => string;
    mmSubtitle: string;
    mmTest: string;
    mmTestCostConfirm: (notes: string) => string;
    mmTestUnsupported: string;
    mmTitle: string;
    mmTtsListed: string;
    mmTtsUnlisted: string;
    mmUnlist: string;
    // 添加模型向导（① 账号 → ② 模型）
    mwAccountCreatedKeyFailed: (reason: string) => string;
    mwAccountMissing: string;
    mwAccountName: string;
    mwAccountNameHint: (auto: string) => string;
    mwAdded: (count: number) => string;
    mwAdvanced: string;
    mwAlreadyAdded: (
      binding: string,
      account: string,
      disabled: boolean,
    ) => string;
    mwApiKey: string;
    mwApiKeyRequired: string;
    mwAuthHeaderName: string;
    mwAuthHeaderRequired: string;
    mwAuthStyle: string;
    mwBackToAccount: string;
    mwBindingName: string;
    mwCapability: string;
    mwChatDisplayName: string;
    mwChatModes: string;
    mwChatMultiHint: string;
    mwChatName: string;
    mwChatNameTaken: (name: string) => string;
    mwCreated: string;
    mwCreatedButDisabled: (count: number) => string;
    mwDisableAccount: string;
    mwEndpoint: string;
    mwEndpointOptional: string;
    mwEndpointRequired: string;
    mwEnvVar: string;
    mwEnvVarRequired: string;
    mwFetchFailed: (reason: string) => string;
    mwFetchedModels: (count: number) => string;
    mwFetchingModels: string;
    mwFetchModels: string;
    mwFailed: string;
    mwKeptDisabled: string;
    mwKeyMode: string;
    mwKeyModeEnv: string;
    mwKeyModeSecret: string;
    mwLeave: string;
    mwManualAdd: string;
    mwManualId: string;
    mwManualTaken: (binding: string, account: string) => string;
    mwModelIdSpace: string;
    mwModelRequired: string;
    mwNameNotRetryable: string;
    mwNewAccount: string;
    mwNext: string;
    mwNoKeyNeeded: string;
    mwNoMasterKey: string;
    mwNoMatch: string;
    mwNotInList: string;
    mwNotRetryable: string;
    mwNoVendor: string;
    mwNoteRank: (rank: number) => string;
    mwNoteRestart: string;
    mwNoteTts: string;
    mwParamRequired: (name: string) => string;
    mwPartialTitle: string;
    mwRequiredParams: string;
    mwRequestRejected: string;
    mwRetryFailed: string;
    mwRetryKey: string;
    mwReuseOption: (name: string, key: string) => string;
    mwSaving: string;
    mwSearchModels: string;
    mwSelectAtLeastOne: string;
    mwSlot: string;
    mwSlotCredential: (field: string) => string;
    mwSlotDefaultModelHint: string;
    mwSlotFixedModel: string;
    mwSlotIdHint: string;
    mwSlotNoEndpoint: string;
    mwSlotOccupied: (name: string) => string;
    mwSlotRequired: string;
    mwSlotVendorMismatch: (preset: string) => string;
    mwStepAccount: string;
    mwStepModels: string;
    mwSubtitle: string;
    mwTitle: string;
    mwTruncated: string;
    mwTtsVisible: string;
    mwVendor: string;
    dataFreshness: string;
    refreshNow: string;
    justNow: string;
    minutesAgo: string;
    chartTabUsage: string;
    chartTabCost: string;
    compositionByModel: string;
    compositionByProvider: string;
    compositionByType: string;
    compositionScopeNote: string;
    providerCostNote: string;
    priceFixBoundaryNote: string;
    emptyNoData: string;
    emptyTypeNoCalls: string;
    mediaRealNone: string;
    mediaEstimatedNone: string;
    mediaCostNone: string;
    externalCallsSubtotal: string;
    subtotalExcludesRows: string;
    externalCallsColType: string;
    externalCallsColReal: string;
    externalCallsColEstimated: string;
    externalCallsColAccounted: string;
    usagePanelNote: string;
    costPanelNote: string;
    runsPanelNote: string;
    llmPanelNote: string;
    dailyTrend: string;
    windowTotal: string;
    peakDay: string;
    noUsageInWindow: string;
    /** B2: scope note under the trend chart title. */
    trendScopeNote: string;
    /** B2: legend labels for stacked bars. */
    legendChat: string;
    legendLlm: string;
    byModel: string;
    subagentTokens: string;
    runsTitle: string;
    noRuns: string;
    colCreatedAt: string;
    colTask: string;
    colUser: string;
    colStatus: string;
    colModel: string;
    colTokens: string;
    colCost: string;
    colDuration: string;
    colError: string;
    stopReasonHint: string;
    tokensLabel: string;
    runsLabel: string;
    costLabel: string;
    allUsers: string;
    allStatuses: string;
    lastNDays: string;
    showingRange: string;
    previous: string;
    next: string;
    loading: string;
    errorNoDatabase: string;
    errorForbidden: string;
    /** Retry button label for inline error states. */
    retry: string;
    // Pricing panel (A2)
    pricingTitle: string;
    pricingSubtitle: string;
    pricingCurrency: string;
    pricingInputPrice: string;
    pricingOutputPrice: string;
    pricingCacheHitPrice: string;
    pricingCacheHitPlaceholder: string;
    pricingSave: string;
    pricingSaving: string;
    pricingReplaceWarning: string;
    pricingSourceDb: string;
    pricingSourceYaml: string;
    pricingSourceUnpriced: string;
    pricingSaveSuccess: string;
    pricingSaveError: string;
    pricingNoDatabase: string;
    pricingModelsRosterError: string;
    pricingRefetchError: string;
    mediaPricingEmpty: string;
    pricingDeleteConfirm: (count: number, names: string) => string;
    // LLM usage panel (C2)
    llmUsageTitle: string;
    llmUsageSubtitle: string;
    llmUsageDomain: string;
    llmUsageCalls: string;
    llmUsageFailedCalls: string;
    llmUsageTokens: string;
    llmUsageCost: string;
    llmUsageEmpty: string;
    llmUsageDomainVideoGen: string;
    llmUsageDomainVimax: string;
    llmUsageDomainWriterAssist: string;
    llmUsageDomainGalleryRecipe: string;
    llmUsageDomainSuggestions: string;
    llmUsageDomainUnknown: string;
    // External calls panel (F2)
    externalCallsTitle: string;
    externalCallsTotal: string;
    externalCallsProvider: string;
    externalCallsTabAll: string;
    externalCallsTabImage: string;
    externalCallsTabVideo: string;
    externalCallsTabTts: string;
    externalCallsTabSearch: string;
    externalCallsTabFetch: string;
    externalCallsTabOcr: string;
    externalCallsTabAsr: string;
    costChartReal: string;
    costChartEstimated: string;
    // Media pricing section
    pricingMagnitudeConfirm: string;
    mediaPricingTitle: string;
    mediaPricingSubtitle: string;
    mediaPricingProvider: string;
    mediaPricingModelId: string;
    mediaPricingModelPlaceholder: string;
    mediaPricingType: string;
    mediaPricingUnit: string;
    mediaPricingPrice: string;
    mediaPricingSourceDefault: string;
    mediaPricingSourceLabel: string;
    mediaPricingRowSave: string;
    mediaPricingRowDelete: string;
    mediaPricingDeleteConfirm: (label: string) => string;
    mediaPricingModelChangeWarn: string;
    mediaPricingInvalidPrice: string;
    callsSuffix: string;
    // PROVIDER_LABELS
    providerGptImage2: string;
    providerSeedream: string;
    providerSeedanceArk: string;
    providerSeedance: string;
    providerQihu: string;
    providerNanoBanana: string;
    providerHappyhorse: string;
    providerDashscope: string;
    providerHailuo: string;
    providerDoubaoTts: string;
    providerQihuTts: string;
    providerQihuSearch: string;
    providerQihuFetch: string;
    providerQihuAsr: string;
    providerDeepseekSearch: string;
    providerDeepseekFetch: string;
    providerDeepseekOcr: string;
    providerDeepseekAsr: string;
    providerDeepseekTts: string;
    providerDoubaoSearch: string;
    providerDoubaoFetch: string;
    providerDoubaoAsr: string;
    providerVolcengine: string;
    providerAiImage: string;
    providerAiVideo: string;
  };

  personalUsage: {
    title: string;
    subtitle: string;
    totalCost: string;
    totalCostHint: string;
    totalTokens: string;
    totalTokensHint: string;
    lastNDays: string;
    all: string;
    filterLabel: string;
    windowLabel: string;
    taskListLabel: string;
    taskColumn: string;
    statusColumn: string;
    loading: string;
    error: string;
    retry: string;
    empty: string;
    completed: string;
    running: string;
    incomplete: string;
    asOfNow: string;
    calculating: string;
    llmCost: string;
    mediaCost: string;
    taskCost: string;
    mediaUnknown: string;
    noModels: string;
    model: string;
    inputTokens: string;
    outputTokens: string;
    cacheReadTokens: string;
    modelTotalTokens: string;
    modelCost: string;
    openOriginal: string;
    deletedBadge: string;
    deletedTitle: string;
    previous: string;
    next: string;
    pageInfo: (from: number, to: number, total: number) => string;
    real: string;
    estimated: string;
    mixed: string;
    expandDetails: string;
    collapseDetails: string;
    footerNote: string;
  };

  // Agents
  agents: {
    title: string;
    newAgent: string;
    emptyTitle: string;
    emptyDescription: string;
    chat: string;
    delete: string;
    deleteConfirm: string;
    deleteSuccess: string;
    newChat: string;
    createPageTitle: string;
    createPageSubtitle: string;
    nameStepTitle: string;
    nameStepHint: string;
    nameStepPlaceholder: string;
    nameStepContinue: string;
    nameStepInvalidError: string;
    nameStepAlreadyExistsError: string;
    nameStepNetworkError: string;
    nameStepCheckError: string;
    nameStepBootstrapMessage: string;
    save: string;
    saving: string;
    saveRequested: string;
    saveHint: string;
    saveCommandMessage: string;
    agentCreatedPendingRefresh: string;
    more: string;
    agentCreated: string;
    startChatting: string;
    backToGallery: string;
    categoryPublic: string;
    categoryCustom: string;
    publicAgents: string;
    customAgents: string;
    noCustomAgents: string;
    newChatGuide: {
      casesTitle: string;
      casesDescription: string;
      loading: string;
      loadFailed: string;
      retry: string;
      draftConfirmTitle: string;
      draftConfirmDescription: string;
      draftConfirmAppend: string;
      draftConfirmReplace: string;
    };
    showcase: {
      howItWorks: string;
      casesTitle: string;
      casesDescription: string;
      itemUnit: string;
      usePrompt: string;
      openCase: string;
      play: string;
      pause: string;
      listen: string;
      transcript: string;
      sources: string;
      close: string;
      downloadOriginal: string;
      downloadSvg: string;
      downloadPptx: string;
      downloadMp3: string;
      slides: string;
      previous: string;
      next: string;
      mediaUnavailable: string;
      playbackError: string;
      filterAll: string;
      filterPoster: string;
      filterCard: string;
      filterComic: string;
      filterDiagram: string;
      svgEditable: string;
      stylePrefix: string;
      caseRecording: string;
      caseSourcePrefix: string;
    };
    newChatGuides: Record<AgentNewChatGuideId, AgentNewChatGuideCopy>;
  };

  // Workspace
  workspace: {
    /** Home hero and the fixed six-capability creation grid. */
    home: {
      heroTitle: string;
      heroKicker: string;
      createHeading: string;
      teacherAlt: string;
      playbackUnavailable: string;
      groups: Record<"video" | "studio", { title: string; kicker: string }>;
      courseItems: Record<
        | "course-video"
        | "ai_image"
        | "ai_video"
        | "creative-studio"
        | "ppt-master"
        | "podcast-studio",
        {
          title: string;
          description: string;
          mediaAlt: string;
          mediaLabel: string;
          tags: readonly string[];
        }
      >;
    };
    works: {
      tabsLabel: string;
      searchLabel: string;
      loading: string;
      loadError: string;
      retry: string;
      empty: (capability: string) => string;
      noResults: string;
      open: string;
      openProject: string;
      updated: string;
      updatedUnknown: string;
      description: string;
      searchPlaceholder: string;
      refresh: string;
      refreshing: string;
      retrying: string;
      count: (count: number) => string;
      clearSearch: string;
      view: string;
      viewWork: (title: string) => string;
      details: string;
      continueEditing: string;
      unnamed: string;
      deliveryFiles: string;
      filesCount: (count: number) => string;
      deliveredState: string;
      partialState: string;
      missingState: string;
      notDeliveredState: string;
      fileInfoUnavailable: string;
      fileMissing: string;
      artifactCleaned: string;
      byDownloadResponse: string;
      mediaError: string;
      unsupportedPreview: string;
      powerPointHint: string;
      emptyFiles: string;
      downloadCurrent: string;
      deleteConfirmTitle: string;
      deleteConfirmDescription: string;
      /** 类型封面：Agent 作品图片封面的 alt（文件名缺失时）。 */
      coverImageAlt: (title: string) => string;
      /** 类型封面：文件名缺失时按 mediaKind 显示的通用标签。 */
      coverVideo: string;
      coverAudio: string;
      coverDocument: string;
      coverImage: string;
      coverOther: string;
    };
  };

  // Conversation
  conversation: {
    noMessages: string;
  };

  // Auth（DSN-003a，2026-09-14：login/setup 页中文化 + 受控校验文案）
  auth: {
    signInSubtitle: string;
    signUpSubtitle: string;
    email: string;
    password: string;
    inviteCode: string;
    signIn: string;
    signUp: string;
    pleaseWait: string;
    emailPlaceholder: string;
    passwordPlaceholder: string;
    inviteCodePlaceholder: string;
    toSignUp: string;
    toSignIn: string;
    backHome: string;
    emailRequired: string;
    emailInvalid: string;
    passwordRequired: string;
    passwordMin: (n: number) => string;
    passwordMismatch: string;
    networkError: string;
    createAdminSubtitle: string;
    createAdminHint: string;
    confirmPassword: string;
    passwordMin8Placeholder: string;
    confirmPlaceholder: string;
    createAdminAccount: string;
    creating: string;
    completeSetupSubtitle: string;
    completeSetupHint: string;
    currentPasswordPlaceholder: string;
    newPasswordPlaceholder: string;
    confirmNewPlaceholder: string;
    completeSetup: string;
    settingUp: string;
    loading: string;
    forgotPassword: string;
    forgotPasswordHint: string;
    /** Forced password change: the new password may not equal the one the user signed in with. */
    passwordReuse: string;
    /** The gateway's own list-shaped 422: the password is on its "too common" list. */
    passwordTooCommon: string;
    /** The session died while the forced-change form was open (reset again / signed out elsewhere). */
    sessionEndedTitle: string;
    sessionEndedHint: string;
    signInAgain: string;
  };

  // Account settings (用户账号系统): profile, invite code, password
  account: {
    profile: {
      title: string;
      avatar: string;
      avatarHint: string;
      uploadAvatar: string;
      changeAvatar: string;
      removeAvatar: string;
      avatarUpdated: string;
      avatarRemoved: string;
      username: string;
      usernameHint: string;
      usernamePlaceholder: string;
      usernameSaved: string;
      emailHint: string;
      role: string;
    };
    /** Messages for the structured profile/avatar error codes (see `core/account/messages`). */
    errors: {
      usernameRequired: string;
      usernameInvalid: string;
      usernameTaken: string;
      avatarTooLarge: string;
      avatarUnsupportedType: string;
      avatarInvalid: string;
      forbidden: string;
      notFound: string;
      generic: string;
      initialPasswordInvalid: string;
      emailAlreadyExists: string;
      adminTargetForbidden: string;
    };
    invite: {
      title: string;
      description: string;
      enable: string;
      codeLabel: string;
      current: (masked: string) => string;
      codePlaceholder: string;
      maxUses: string;
      unlimited: string;
      expiresAt: string;
      used: (used: number, max: string) => string;
      save: string;
      saving: string;
      saved: string;
    };
    password: {
      title: string;
      description: string;
      update: string;
      updating: string;
      updated: string;
    };
    signOut: string;
    /** Settings → User management (admin only): the user list and the edit-user dialog. */
    users: {
      title: string;
      description: string;
      searchPlaceholder: string;
      search: string;
      columns: {
        user: string;
        email: string;
        role: string;
        createdAt: string;
        status: string;
        actions: string;
      };
      usernameNotSet: string;
      statusNormal: string;
      edit: string;
      empty: string;
      retry: string;
      pagePrev: string;
      pageNext: string;
      pageInfo: (page: number, totalPages: number, total: number) => string;
      editTitle: string;
      editDescription: string;
      /** The "New user" button and the title of the create dialog. */
      create: string;
      createDescription: string;
      createInitialPassword: string;
      createInitialPasswordHint: string;
      createUsername: string;
      createRoleNote: string;
      createSubmit: string;
      /** Shown after a creation succeeded; `email` is the normalized login address from the response. */
      createdNotice: (email: string) => string;
      confirmTitle: string;
      confirmWarning: string;
      confirmFinalNote: string;
      confirmBack: string;
      confirmCreate: string;
      /** The row button and the title of the reset dialog. */
      reset: string;
      resetConfirm: (email: string) => string;
      resetConfirmAction: string;
      resetResultTitle: string;
      resetResultHint: string;
    };
  };

  // Chats
  chats: {
    searchChats: string;
    pinChat: string;
    unpinChat: string;
    pinChatFailed: string;
    /** P2-1/BUG-003（2026-09-14）：会话删除确认弹层文案。 */
    deleteChatConfirmTitle: string;
    deleteChatConfirmDescription: string;
    deleteChatConfirmAction: string;
    /** DEF-4（2026-10-07）：剪贴板被拒时的分享链接兜底弹层文案。 */
    shareFallbackTitle: string;
    shareFallbackDescription: string;
  };

  // Page titles (document title)
  pages: {
    appName: string;
    chats: string;
    newChat: string;
    untitled: string;
  };

  // Tool calls
  toolCalls: {
    moreSteps: (count: number) => string;
    lessSteps: string;
    executeCommand: string;
    presentFiles: string;
    needYourHelp: string;
    useTool: (toolName: string) => string;
    searchForRelatedInfo: string;
    searchForRelatedImages: string;
    searchFor: (query: string) => string;
    searchForRelatedImagesFor: (query: string) => string;
    searchOnWebFor: (query: string) => string;
    viewWebPage: string;
    listFolder: string;
    readFile: string;
    writeFile: string;
    writeTodos: string;
    skillInstallTooltip: string;
    /** PR-2 4.6：工具详情面板（D4 常显默认收起）。 */
    details: string;
    input: string;
    result: string;
    error: string;
    noResult: string;
    emptyResult: string;
    truncated: string;
    callId: string;
    toolName: string;
  };

  // Uploads
  uploads: {
    uploading: string;
    uploadingFiles: string;
  };

  // Conversation recovery entry points (PR3)
  recovery: {
    disconnected: string;
    reconnect: string;
    reconnecting: string;
    cancelFailed: string;
    retryCancel: string;
    stopFailed: (message: string) => string;
    stopTimeout: (seconds: number) => string;
  };

  // Subtasks
  subtasks: {
    subtask: string;
    executing: (count: number) => string;
    in_progress: string;
    completed: string;
    failed: string;
    cancelled: string;
  };

  // Token Usage
  tokenUsage: {
    title: string;
    label: string;
    input: string;
    output: string;
    total: string;
    unavailable: string;
    unavailableShort: string;
    /** D3（2026-09-23）：thread 累计 tokens 超过任务告警线时的徽章悬浮提示。 */
    overBudgetHint: string;
  };

  // LLM empty-response fallback card (B2, 2026-09-23 plan DEF-03/OBS-02)
  errorFallback: {
    title: string;
    retry: string;
  };

  // Shortcuts
  shortcuts: {
    /** DSN-002（2026-09-14）：⌘K 页面导航组标题。 */
    pages: string;
    searchActions: string;
    noResults: string;
    actions: string;
    keyboardShortcuts: string;
    keyboardShortcutsDescription: string;
    openCommandPalette: string;
    toggleSidebar: string;
  };

  // Settings
  settings: {
    title: string;
    description: string;
    sections: {
      account: string;
      users: string;
      appearance: string;
      memory: string;
      tools: string;
      skills: string;
      channels: string;
      notification: string;
      about: string;
    };
    channels: {
      title: string;
      description: string;
      configure: string;
      configureChannel: (name: string) => string;
      enabled: (name: string) => string;
      disabled: (name: string) => string;
      confirmDelete: string;
      deleted: (name: string) => string;
      saved: string;
    };
    memory: {
      title: string;
      description: string;
      empty: string;
      exportButton: string;
      exportSuccess: string;
      importButton: string;
      importConfirmTitle: string;
      importConfirmDescription: string;
      importFileLabel: string;
      importInvalidFile: string;
      importSuccess: string;
      manualFactSource: string;
      addFact: string;
      addFactTitle: string;
      editFactTitle: string;
      addFactSuccess: string;
      editFactSuccess: string;
      clearAll: string;
      clearAllConfirmTitle: string;
      clearAllConfirmDescription: string;
      clearAllSuccess: string;
      factDeleteConfirmTitle: string;
      factDeleteConfirmDescription: string;
      factDeleteSuccess: string;
      factContentLabel: string;
      factCategoryLabel: string;
      factConfidenceLabel: string;
      factContentPlaceholder: string;
      factCategoryPlaceholder: string;
      factConfidenceHint: string;
      factSave: string;
      factValidationContent: string;
      factValidationConfidence: string;
      noFacts: string;
      summaryReadOnly: string;
      memoryFullyEmpty: string;
      factPreviewLabel: string;
      searchPlaceholder: string;
      filterAll: string;
      filterFacts: string;
      filterSummaries: string;
      noMatches: string;
      markdown: {
        overview: string;
        userContext: string;
        work: string;
        personal: string;
        topOfMind: string;
        historyBackground: string;
        recentMonths: string;
        earlierContext: string;
        longTermBackground: string;
        updatedAt: string;
        facts: string;
        empty: string;
        table: {
          category: string;
          confidence: string;
          confidenceLevel: {
            veryHigh: string;
            high: string;
            normal: string;
            unknown: string;
          };
          source: string;
          createdAt: string;
          view: string;
        };
      };
    };
    appearance: {
      themeTitle: string;
      themeDescription: string;
      system: string;
      light: string;
      dark: string;
      systemDescription: string;
      lightDescription: string;
      darkDescription: string;
      languageTitle: string;
      languageDescription: string;
    };
    tools: {
      title: string;
      description: string;
      adminOnly: string;
    };
    skills: {
      title: string;
      description: string;
      createSkill: string;
      emptyTitle: string;
      emptyDescription: string;
      emptyButton: string;
      /** OBS-1 (2026-10-07): legacy-tab empty copy (no create CTA). */
      emptyLegacyTitle: string;
      emptyLegacyDescription: string;
      /** 收尾复核批（2026-10-07）：非 admin 在 legacy tab 的行内禁用提示。 */
      legacyAdminOnlyHint: string;
    };
    notification: {
      title: string;
      description: string;
      requestPermission: string;
      deniedHint: string;
      testButton: string;
      testTitle: string;
      testBody: string;
      notSupported: string;
    };
  };

  voiceTwin: {
    title: string;
    description: string;
    upload: string;
    record: string;
    statusTraining: string;
    statusReady: string;
    statusFailed: string;
    statusUploading: string;
    statusPending: string;
    statusExtracting: string;
    statusConverting: string;
    statusSynthesizing: string;
    statusComposing: string;
    submittedGenerating: string;
    submitFailed: string;
    taskDeleted: string;
    deleteTaskConfirm: string;
    acceptLayoutDiff: string;
    fontGateHint: string;
    noVoicesHint: string;
    changeAudio: string;
    uploadHint: string;
    supportedFormats: string;
    voiceNamePlaceholder: string;
    modelType: string;
    submitTraining: string;
    submitting: string;
    synthesize: string;
    synthesizeTitle: string;
    synthesizePlaceholder: string;
    synthesizeButton: string;
    synthesizing: string;
    speedRatio: string;
    outputFormat: string;
    deleteConfirm: string;
    deleteButton: string;
    deleting: string;
    prescreenFailed: string;
    prescreenPass: string;
    durationLabel: string;
    noVoices: string;
    minimumDurationHint: string;
    backToUpload: string;
    teleprompterText: string;
    customText: string;
    localPrescreenFailed: string;
    speakerIdPlaceholder: string;
    speakerIdRequired: string;
    fileTooLarge: string;
    scriptToAudio: string;
    selectVoice: string;
    scriptPlaceholder: string;
    generateAudio: string;
    generating: string;
    pptToVideo: string;
    pptDropHint: string;
    pptFileHint: string;
    preset: string;
    generateVideo: string;
    subtitleOverlay: string;
    subtitleHint: string;
    productionHistory: string;
    docToAudio: string;
    docDropHint: string;
    docFileHint: string;
    docExtracting: string;
    docPreview: string;
    docDirectGenerate: string;
    docTruncated: string;
    docCharCount: string;
    docEstimatedTime: string;
    // -- Voice Twin UX Upgrade --
    tabVoiceManagement: string;
    tabProduction: string;
    smartSegmentation: string;
    mergeAndGenerate: string;
    removeSegment: string;
    charsUnit: string;
    myVoices: string;
    searchVoice: string;
    noVoiceFound: string;
  };
}
