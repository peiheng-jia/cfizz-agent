const EXPECTED_API_REVISION = 20;
const LOCAL_UPLOAD_CHUNK_BYTES = 16 * 1024 * 1024;
const LOCAL_UPLOAD_SUFFIXES = new Set(['.cool','.mcool','.bw','.bigwig','.gtf','.gff','.gff3','.bed','.bedpe','.tsv','.txt','.npy']);
const storedFigureZoom = Number.parseInt(localStorage.getItem('cfizz-figure-zoom') || '', 10);
const state = { sessionId: null, session: null, chatSessionPromise: null, activeJob: null, activeJobInfo: null, previewSessionId: null, previewVersionId: null, datasetActionInFlight: false, datasetPreviewController: null, provider: 'local', planners: [], figureTypes: [], referenceBuilds: [], datasetScan: null, datasetSources: [], activeDatasetKey: null, pendingDatasetPath: null, pendingDatasetOptions: null, datasetSourceRestoring: false, activeWorkflow: null, pendingPairing: null, fileOverrides: {}, contextActiveSourceKey: null, contextFileRole: 'all', contextSelectedPaths: null, contextShowAllSelected: false, contextDraftSelection: null, contextPickerSourceKey: null, contextPickerRole: 'compatible', contextPickerDirectories: {}, recentWorkspaceOperation: null, renderTimer: null, renderStartedAt: null, language: localStorage.getItem('cfizz-language') || 'zh-CN', regionEdited: false, figureZoom: Number.isFinite(storedFigureZoom) && storedFigureZoom >= 40 && storedFigureZoom <= 200 ? storedFigureZoom : 80 };
const $ = (id) => document.getElementById(id);

function openDialog(id, focusId='') {
  const dialog = $(id);
  if (!dialog) return;
  // Dialogs are declared beside the controls they configure, but those
  // controls can live inside a hidden sidebar tab. Native <dialog> elements
  // remain suppressed by a display:none ancestor even after showModal().
  // Portal them to <body> so right-pane actions can always open them.
  if (dialog.parentElement !== document.body) document.body.appendChild(dialog);
  if (dialog.open) return;
  // Apply the lightweight background state before promoting the native
  // dialog to the top layer, avoiding one expensive full-workspace frame.
  document.body.classList.add('dialog-open');
  try {
    dialog.showModal();
  } catch (error) {
    document.body.classList.remove('dialog-open');
    throw error;
  }
  requestAnimationFrame(() => {
    const target = focusId ? $(focusId) : dialog.querySelector('button, input, select, textarea');
    target?.focus({preventScroll:true});
  });
}
function closeDialog(id) {
  const dialog = $(id);
  if (dialog?.open) dialog.close();
}

function openDataManagementDialog() {
  // Opening a modal above a large SVG, a long chat transcript and a file
  // inventory can force Chromium to repaint all three layers.  Stop the
  // background viewport request first; the dialog itself does not need a
  // fresh preview just to become visible.
  cancelDatasetRegionPreview();
  openDialog('dataDialog', 'chooseLocalFiles');
}

function applyFigureZoom() {
  const image = $('figureImage');
  const canvas = $('canvas');
  const range = $('figureZoom');
  const output = $('figureZoomValue');
  const zoom = Math.min(200, Math.max(40, Number(state.figureZoom) || 80));
  range.value = String(zoom);
  output.value = `${zoom}%`;
  output.textContent = `${zoom}%`;
  if (image.hidden || !image.complete || !image.naturalWidth || !image.naturalHeight) return;
  const canvasStyle = window.getComputedStyle(canvas);
  const horizontalPadding = parseFloat(canvasStyle.paddingLeft) + parseFloat(canvasStyle.paddingRight);
  const availableWidth = Math.max(1, canvas.clientWidth - horizontalPadding);
  // Tall track figures need vertical scrolling. Fitting their full height into
  // the viewport would shrink every gene label after the renderer spaced it.
  const fitScale = availableWidth / image.naturalWidth;
  const displayScale = fitScale * (zoom / 100);
  image.style.width = `${Math.max(1, Math.round(image.naturalWidth * displayScale))}px`;
  image.style.height = `${Math.max(1, Math.round(image.naturalHeight * displayScale))}px`;
  canvas.scrollLeft = Math.max(0, (canvas.scrollWidth - canvas.clientWidth) / 2);
  canvas.scrollTop = Math.max(0, (canvas.scrollHeight - canvas.clientHeight) / 2);
}
function setFigureZoom(value) {
  state.figureZoom = Math.min(200, Math.max(40, Number(value) || 80));
  localStorage.setItem('cfizz-figure-zoom', String(state.figureZoom));
  applyFigureZoom();
}
let figureZoomFrame = null;
function scheduleFigureZoom() {
  if (figureZoomFrame) cancelAnimationFrame(figureZoomFrame);
  figureZoomFrame = requestAnimationFrame(() => {
    figureZoomFrame = null;
    applyFigureZoom();
  });
}

function datasetRegionMode() {
  return $('datasetRegionMode')?.value === 'manual' ? 'manual' : 'auto';
}
function isGenomeWideSaddle() {
  return $('figureTypeSelect')?.value === 'compartment_saddle';
}
function datasetQuery() {
  if (isGenomeWideSaddle()) return null;
  return datasetRegionMode() === 'manual' ? ($('datasetGene').value.trim() || null) : null;
}
function parseRegionInput(value) {
  const text = String(value || '').trim().replaceAll('，', ',');
  const match = text.match(/^(chr[0-9xywm]+|[0-9xywm]+)\s*(?::\s*([\d,.]+)\s*([kmg]?)(?:bp|b)?\s*[-–—到]\s*([\d,.]+)\s*([kmg]?)(?:bp|b)?)?$/i);
  if (!match) return null;
  const scale = (raw, suffix) => Number.parseFloat(String(raw).replaceAll(',', '')) * ({k:1e3,m:1e6,g:1e9}[String(suffix || '').toLowerCase()] || 1);
  if (!match[2]) return {chrom:match[1], start:0, end:2_000_000};
  const start = scale(match[2], match[3]);
  const end = scale(match[4], match[5]);
  return Number.isFinite(start) && Number.isFinite(end) && end > start ? {chrom:match[1], start, end} : null;
}
function datasetRegionError() {
  if (isGenomeWideSaddle()) return '';
  if (datasetRegionMode() !== 'manual') return '';
  const value = $('datasetGene').value.trim();
  if (!value) return t('regionEmpty');
  const chromosomeLike = /^(?:chr)?(?:[0-9]+|[xywm])(?::|$)/i.test(value);
  return chromosomeLike && !parseRegionInput(value) ? t('regionInvalid') : '';
}
function setDatasetRegionStatus(text, tone='') {
  const status = $('datasetRegionStatus');
  if (!status) return;
  status.textContent = text;
  status.className = `dataset-region-status${tone ? ` ${tone}` : ''}`;
}
function formatViewport(viewport) {
  return `${viewport.chrom}:${formatBp(Number(viewport.start))}–${formatBp(Number(viewport.end))}`;
}
let datasetRegionPreviewTimer = null;
let datasetRegionPreviewRequest = 0;
function cancelDatasetRegionPreview() {
  clearTimeout(datasetRegionPreviewTimer);
  datasetRegionPreviewTimer = null;
  datasetRegionPreviewRequest += 1;
  state.datasetPreviewController?.abort();
  state.datasetPreviewController = null;
}
function beginDatasetAction() {
  if (state.datasetActionInFlight || state.activeJob) {
    setStatus(
      state.language === 'en' ? 'A figure task is already running' : '已有绘图任务正在处理',
      'running',
      state.language === 'en' ? 'Wait for the current task to finish before submitting another.' : '请等待当前任务完成，不需要重复点击。',
    );
    return false;
  }
  state.datasetActionInFlight = true;
  cancelDatasetRegionPreview();
  updateDatasetSelectionSummary(false);
  return true;
}
function finishDatasetAction() {
  state.datasetActionInFlight = false;
  updateDatasetSelectionSummary(false);
}
function scheduleDatasetRegionPreview(delay=350) {
  clearTimeout(datasetRegionPreviewTimer);
  const requestId = ++datasetRegionPreviewRequest;
  state.datasetPreviewController?.abort();
  state.datasetPreviewController = null;
  if (!state.datasetScan || state.datasetActionInFlight || state.activeJob) return;
  const error = datasetRegionError();
  if (error) { setDatasetRegionStatus(error, 'error'); return; }
  setDatasetRegionStatus(t('regionPreviewing'), 'checking');
  datasetRegionPreviewTimer = setTimeout(() => { void previewDatasetRegion(requestId); }, delay);
}
async function previewDatasetRegion(requestId) {
  if (requestId !== datasetRegionPreviewRequest || !state.datasetScan || state.datasetActionInFlight || state.activeJob) return;
  if (isGenomeWideSaddle()) {
    setDatasetRegionStatus(t('saddleGenomeWide'), 'ready');
    return;
  }
  const item = currentFigureTypeItem();
  const readiness = workflowReadiness(item);
  if (!item || !readiness.ready) {
    setDatasetRegionStatus(t('regionNeedsInputs', readiness.missing || t('requiredInput')));
    return;
  }
  const bindings = confirmedBindings(item, selectedDatasetPaths());
  if (item.input_contract?.pairing?.requires_confirmation && !bindings.length) {
    setDatasetRegionStatus(state.language === 'en' ? 'Confirm sample pairings before previewing.' : '确认样本配对后可预览范围。');
    return;
  }
  const controller = new AbortController();
  state.datasetPreviewController?.abort();
  state.datasetPreviewController = controller;
  try {
    const response = await api('/api/sessions/from-dataset', {
      method:'POST',
      signal:controller.signal,
      body:JSON.stringify({
        session_id:`viewport_preview_${Date.now()}`,
        preview_only:true,
        workflow_bindings:bindings, pairings_confirmed:bindings.length > 0,
        path:state.datasetScan.path,
        source_paths:state.datasetScan.sourcePaths || [state.datasetScan.path],
        gene:datasetQuery(),
        reference_build:selectedReferenceBuild(),
        selected_paths:selectedDatasetPaths(),
        figure_type:$('figureTypeSelect').value || 'hic_triangle',
        window:500000,
        resolution:selectedResolutionValue(),
        file_overrides:fileOverridesPayload(),
        render:false,
      }),
    });
    if (requestId !== datasetRegionPreviewRequest) return;
    const viewport = response.spec?.viewport;
    if (!viewport) throw new Error(t('regionPreviewUnavailable'));
    const label = formatViewport(viewport);
    if (datasetRegionMode() === 'manual') {
      setDatasetRegionStatus(t('regionManualExpected', $('datasetGene').value.trim(), label), 'ready');
    } else {
      const reason = state.language === 'zh-CN' ? response.spec?.metadata?.viewport_reason : '';
      setDatasetRegionStatus(t('regionAutoExpected', label, reason), 'ready');
    }
  } catch (error) {
    if (error?.name === 'AbortError') return;
    if (requestId !== datasetRegionPreviewRequest) return;
    setDatasetRegionStatus(error.message || t('regionPreviewUnavailable'), datasetRegionMode() === 'manual' ? 'error' : '');
  } finally {
    if (state.datasetPreviewController === controller) state.datasetPreviewController = null;
  }
}
function updateDatasetRegionControl() {
  const input = $('datasetGene');
  if (!input) return;
  const mode = $('datasetRegionMode');
  if (isGenomeWideSaddle()) {
    cancelDatasetRegionPreview();
    if (mode) mode.disabled = true;
    input.disabled = true;
    input.placeholder = t('saddleGenomeWideShort');
    state.regionEdited = false;
    setDatasetRegionStatus(t('saddleGenomeWide'), 'ready');
    return;
  }
  if (mode) mode.disabled = false;
  const manual = datasetRegionMode() === 'manual';
  input.disabled = !manual;
  input.placeholder = t(manual ? 'regionManualPlaceholder' : 'regionAutoPlaceholder');
  state.regionEdited = manual;
  const error = datasetRegionError();
  if (error) { setDatasetRegionStatus(error, 'error'); return; }
  if (!state.datasetScan) {
    setDatasetRegionStatus(t(manual ? 'regionManualWaiting' : 'regionAutoWaiting'));
    return;
  }
  scheduleDatasetRegionPreview(100);
}
function requireValidDatasetRegion() {
  if (isGenomeWideSaddle()) return true;
  const error = datasetRegionError();
  if (!error) return true;
  setDatasetRegionStatus(error, 'error');
  $('datasetGene').scrollIntoView({behavior:'smooth', block:'center'});
  $('datasetGene').focus({preventScroll:true});
  return false;
}

const messages = {
  'zh-CN': {
    historyLanguageNote:'语言已切换；之前的对话保持原来的语言。',
    usageTitle:'本会话 Token 用量', usageDownload:'导出本会话 CSV',
    publicationPreset:'出版版式', publicationPresetApplied:'已应用当前图支持的出版版式参数。',
    layoutSettings:'版式与比较', comparisonPreset:'比较预设', loopPreset:'Loop 预设',
    ariaWorkspace:'工作区', ariaPlanner:'选择对话理解 API', ariaProvider:'要配置的 API', ariaModel:'模型名称', ariaRegionMode:'绘图区域选择方式', ariaReference:'参考注释来源', ariaFigureAvailability:'图形可用状态', ariaFigureType:'选择图类型', ariaBasicFigures:'选择基础图形', ariaResolution:'选择共同分辨率', ariaRenderProgress:'预计绘图进度', ariaCloseHistory:'关闭历史版本', ariaFileCategories:'文件分类', ariaFileList:'文件列表',
    contextTitle:'数据与可视化', contextManage:'管理数据', contextSelection:'当前选择', contextEmptyDetail:'导入数据后，Agent 会同步理解这里的文件与可用图形。', contextAnalysisFiles:'分析文件', contextAnalysisHint:'参与当前绘图规划', contextSelectedFiles:'已选择的文件', contextMatchHint:'按图形自动匹配输入', contextChooseFiles:'选择文件', contextNoFiles:'尚未选择文件', contextAvailableFigures:'可生成图形', contextFilterHint:'按当前数据筛选', contextDialogTitle:'选择分析文件', contextDialogHint:'先选择要参与分析的数据，系统会据此判断可以生成哪些图形。', contextSearch:'搜索', contextSearchPlaceholder:'输入文件名、样本或类型', contextSelectRecognized:'选择全部已识别', contextSelectVisible:'全选当前列表', contextName:'名称', contextType:'类型', contextSample:'样本', contextStatus:'状态', contextCancel:'取消', contextApply:'应用选择',
    subtitle:'对话式 Hi-C 可视化', loadDemo:'载入 FOXJ1 示例', undo:'撤销', redo:'重做', chat:'对话', dataApi:'出图与设置',
    addDataStep:'添加数据源', regionSettingsStep:'设置绘图范围', localImportTitle:'从本机上传', localImportHint:'选择一个或多个数据文件，也可以保留文件夹结构整体上传。', chooseLocalFiles:'选择文件', chooseLocalFilesHint:'可多选', chooseLocalFolder:'选择文件夹', chooseLocalFolderHint:'保留目录结构', serverImportTitle:'使用服务器目录', serverImportHint:'适合管理员或已经通过 SFTP 上传的数据。', uploadPreparing:'正在准备上传……', uploadScanning:'上传完成，正在识别数据……', localUploadComplete:(count)=>`已上传 ${count} 个文件并加入当前工作区。`, localUploadSelection:(count,size)=>`共 ${count} 个文件 · ${size}`, localUploadFile:(index,total,name)=>`第 ${index}/${total} 个：${name}`, localUploadSkipped:(count)=>`已跳过 ${count} 个不支持的文件。`,
    figureReady:'可生成', figureNeedsData:'需补数据', figureWaitingData:'待导入数据', figureUnavailable:'暂不可用', figureAutoSelect:'将自动匹配已导入文件', figureMissingDetail:(value)=>`缺少：${value}`,
    speciesHuman:'人类', speciesMouse:'小鼠', builtInReference:'内置', userReference:'用户注释', referenceComplete:(release,count)=>`${release}${count ? ` · ${Number(count).toLocaleString('zh-CN')} 个基因` : ''}`, referenceUserAnnotation:(name)=>`已选择 ${name} · 请确认坐标版本一致`, referenceCoordinatesOnly:'坐标绘图可用 · 使用基因名时需导入匹配版本的 GTF/GFF', referenceCatalogUnavailable:'暂时无法读取参考注释目录。',
    dialogueApi:'理解模式', connectAi:'API 配置', memoryOnly:'临时保存', apiKeyPlaceholder:'输入 API Key',
    loadingConfig:'正在读取配置……', keySecretHint:'密钥仅保存在内存，服务重启后清除。', backToWorkflows:'返回工作流',
    show:'显示', hide:'隐藏', connectUse:'连接并使用', disconnect:'断开并清除', startHic:'单个 Hi-C 文件', dataSource:'数据源',
    load:'导入数据源', importedSources:'已导入数据源', sessionOnlySources:'勾选本次要合并使用的数据来源。', activeSource:'当前', switchSource:'切换', includedSource:'已加入', excludedSource:'未加入', refreshSource:'刷新', removeSource:'移除', sourceCount:(n)=>`${n} 个`, sourceSelectionCount:(selected,total)=>`${selected}/${total} 已加入`, sourceMeta:(hic, files)=>`${hic} 个 Hi-C · ${files} 个文件`, sourceSwitched:(name)=>`已切换到 ${name}`, sourceIncluded:(name,n)=>`已加入 ${name}，当前合并 ${n} 个数据源`, sourceExcluded:(name)=>`已暂停使用 ${name}`, sourceImported:(name)=>`已导入 ${name}`, sourceRefreshed:(name)=>`已刷新 ${name}`, sourceRemoved:(name)=>`已从当前页面移除 ${name}（磁盘文件未删除）`, noSourceSelected:'请在“导入 / 管理数据”中至少加入一个数据源。', combinedSourceSummary:(sources,hic,tracks,files)=>`已合并 ${sources} 个数据源 · ${hic} 个 Hi-C · ${tracks} 条轨道/注释 · 共 ${files} 个文件`, workspaceStatus:'当前工作区', dataWorkspaceEmpty:'尚未导入数据', dataWorkspaceEmptyHint:'导入 .cool/.mcool 文件或实验目录后开始绘图。', dataWorkspaceReady:(included,total)=>included === total ? `${included} 个数据源已就绪` : `${included}/${total} 个数据源已加入`, dataWorkspaceReadyHint:(hic,tracks,files)=>`${hic} 个 Hi-C · ${tracks} 条轨道/注释 · ${files} 个文件`, manageData:'导入 / 管理数据', dialogueSettings:'对话设置', dialogueSettingsTitle:'对话理解设置', dialogueSettingsHint:'选择理解模式，或连接 OpenAI / DeepSeek。', importDataTitle:'导入与管理数据', importDataHint:'添加来源、设置绘图区域，并管理本次使用的数据。', close:'关闭', done:'完成', figureType:'图类型', figureGenerate:'图形与生成', figureGenerateHint:'先选择要生成的图；下方文件用于微调输入。', figureGenerateCompactHint:'选择图形，确认输入后直接生成。', selectedFigure:'当前图形', selectFigureType:'选择图类型', figureSelection:'选择图形', figureSelectionHint:'先选择基础图形；复杂分析可从下方工作流进入。', directFigures:'基础图形', figureRequires:(value)=>`需要 ${value}`, inputDetails:'绘图输入与分辨率', inputDetailsHint:'需要时展开调整文件和共同分辨率。', advanced:'高级', applyCurrent:'应用到当前图', selectFigure:'选择图类型后生成', vectorPreview:'SVG 高清预览', rasterPreview:'PNG 预览', scanDataset:'实验目录', scanDirectory:'扫描目录', resolutionChoice:'共同分辨率', resolutionAuto:'自动选择',
    targetGene:'基因或范围（如 FOXJ1、chr1:1-2Mb）', drawingRegion:'绘图区域', regionAuto:'自动推荐', regionManual:'指定区域', referenceGenome:'参考注释', regionAutoPlaceholder:'由系统根据图类型与所选文件推荐', regionManualPlaceholder:'输入基因名或范围，如 MYC、chr1:25-45Mb', regionAutoWaiting:'导入数据并选择图类型后，将在这里显示预计范围。', regionManualWaiting:'导入数据后将验证并显示实际绘图范围。', regionEmpty:'请输入基因名或染色体范围。', regionInvalid:'区域格式不正确，请输入如 chr1:25-45Mb。', regionPreviewing:'正在计算预计绘图范围……', regionNeedsInputs:(missing)=>`补齐当前图所需输入后，将显示预计范围（缺少：${missing}）。`, requiredInput:'所需输入', regionManualExpected:(input,region)=>`已识别“${input}”，生成时将使用 ${region}。`, regionAutoExpected:(region,reason)=>`预计使用 ${region}${reason ? ` · ${reason}` : ' · 根据当前图类型与所选文件自动推荐。'}`, regionPreviewUnavailable:'暂时无法计算预计范围。', saddleGenomeWide:'Compartment Saddle 是全基因组聚合分析，不使用局部绘图区域；系统会自动采用 E1 文件的分辨率。', saddleGenomeWideShort:'全基因组聚合，无需填写区域', specifyRegion:'请指定绘图区域', humanHg38:'内置 · hg38 / GRCh38', authorizationTitle:'需要授权新目录', authorizationMessage:(path)=>`新数据源“${path}”尚未授权。已导入的数据会继续保留，授权后将自动扫描这个目录。`, authorizationFailed:(message)=>`授权未完成：${message}`, authorizationDismiss:'暂不处理', authorizeRetry:'授权并重新扫描', authorizing:'正在授权…', buildSelected:'生成图形', buildMultiomics:'生成默认整合图', addOverlays:'添加 TAD / Loop 标注', confirmPairing:'我已确认以上样本对应关系', sampleName:'样本名', detectedRole:'数据角色',
    loadingTypes:'正在读取图类型……', serverAuth:'', datasetHint:'本机文件会先上传到服务器并自动识别；也可以使用服务器上的现有目录。', dataPathPlaceholder:'/data/sample.mcool 或 /data/case1', datasetPathPlaceholder:'E:\\project\\case1 或 /data/case1', combinedWorkflows:'', combinedWorkflowsHint:'', workflowCatalog:'更多 CFIZZ 工作流', useWorkflow:'选择文件', missingData:'补充数据', workflowNeeds:'需要', selectAll:'全选', clearAll:'清空', selectRecommended:'推荐选择', workflowInputs:'选择本次工作流使用的文件', buildWorkflow:'生成', addTracks:'添加轨道到当前图', addingTracks:'正在添加轨道', trackAlreadyPresent:'所选轨道已经在当前图中，无需重复添加。', tracksNotIncluded:'所选图形的 CFIZZ 接口没有整合轨道面板；本次只生成 Hi-C 图，已选轨道仍保留在会话中。', uploadSupplement:'上传补充文件', uploading:'正在上传补充文件……', uploadDone:'补充完成，正在重新扫描……', loadFigureFirst:'请先载入 Hi-C 文件或扫描实验目录。', workflowQueued:'已提交工作流请求；系统会复用当前数据，缺少输入时会提示。', workflowBuilding:'正在根据所选数据创建图形……', workflowCreated:'已根据所选数据创建图形，之后可以继续用对话修改。',
    welcomeMessage:'CFIZZ Agent 已就绪。请导入实验数据或载入示例；我会结合当前选择的文件、可用图形与最近对话，协助生成和调整可视化。',
    chatPlaceholder:'描述要生成的图，或说明需要调整的区域、轨道和样式……', sendDraw:'发送', enterHint:'Enter 发送 · Shift+Enter 换行', currentFigure:'CURRENT FIGURE', noFigure:'尚未载入图形',
    history:'历史版本', startConversation:'尚未生成图形', emptyHint:'导入数据或载入示例后，当前图和历史版本将在这里显示。', previewSize:'预览大小', fitWindow:'适应宽度',
    versionHistory:'版本历史', historyHint:'选择任一版本恢复并重新绘图', region:'区域', resolution:'分辨率', version:'版本', download:'下载',
    checking:'检测中', localRules:'本地规则', unknownStatus:'状态未知', waiting:'等待开始', rendering:'正在生成图形', queued:'等待绘图资源', drawing:'正在渲染图形', cancelling:'正在取消', cancelled:'已取消生成', cancelRender:'取消生成', stoppingRender:'正在停止计算进程……',
    completed:'绘图完成', failed:'绘图失败', elapsed:(n)=>`已用时 ${n}`, estimatedProgress:(n)=>`预计 ${n}%`, eta:(value)=>`预计还需 ${value}`, etaQueued:(value)=>`预计约 ${value} 后完成`, etaCalculating:'正在估算剩余时间', etaOverrun:'已超过初始预估，仍在计算', preparing:'正在准备数据与绘图参数……', current:'当前', figureEdit:'图形修改', extraInput:'（需额外输入）', tracksExcluded:'（不含已选轨道）'
  },
  en: {
    historyLanguageNote:'Language changed. Earlier chat messages remain in their original language.',
    usageTitle:'Session token usage', usageDownload:'Export session CSV',
    publicationPreset:'Publication preset', publicationPresetApplied:'Applied the publication settings supported by this figure.',
    layoutSettings:'Layout and comparison', comparisonPreset:'Comparison preset', loopPreset:'Loop preset',
    ariaWorkspace:'Workspace', ariaPlanner:'Choose chat interpretation API', ariaProvider:'API provider to configure', ariaModel:'Model name', ariaRegionMode:'Figure region mode', ariaReference:'Reference annotation source', ariaFigureAvailability:'Figure availability', ariaFigureType:'Choose figure type', ariaBasicFigures:'Choose a basic figure', ariaResolution:'Choose shared resolution', ariaRenderProgress:'Estimated rendering progress', ariaCloseHistory:'Close version history', ariaFileCategories:'File categories', ariaFileList:'File list',
    contextTitle:'Data & visualization', contextManage:'Manage data', contextSelection:'Current selection', contextEmptyDetail:'After importing data, the agent will track the files and available figure types here.', contextAnalysisFiles:'Analysis files', contextAnalysisHint:'Used in the current figure plan', contextSelectedFiles:'Selected files', contextMatchHint:'Inputs match the figure automatically', contextChooseFiles:'Choose files', contextNoFiles:'No files selected', contextAvailableFigures:'Available figures', contextFilterHint:'Filtered by current data', contextDialogTitle:'Choose analysis files', contextDialogHint:'Select data for analysis to see which figures can be built.', contextSearch:'Search', contextSearchPlaceholder:'File name, sample, or type', contextSelectRecognized:'Select all recognized', contextSelectVisible:'Select all visible', contextName:'Name', contextType:'Type', contextSample:'Sample', contextStatus:'Status', contextCancel:'Cancel', contextApply:'Apply selection',
    subtitle:'Conversational Hi-C visualization', loadDemo:'Load FOXJ1 demo', undo:'Undo', redo:'Redo', chat:'Chat', dataApi:'Figure & settings',
    addDataStep:'Add a data source', regionSettingsStep:'Set the figure region', localImportTitle:'Upload from this computer', localImportHint:'Choose one or more data files, or upload a folder while preserving its structure.', chooseLocalFiles:'Choose files', chooseLocalFilesHint:'Multiple allowed', chooseLocalFolder:'Choose folder', chooseLocalFolderHint:'Keep folder structure', serverImportTitle:'Use a server directory', serverImportHint:'For administrators or data already uploaded with SFTP.', uploadPreparing:'Preparing upload…', uploadScanning:'Upload complete; identifying data…', localUploadComplete:(count)=>`${count} file${count === 1 ? '' : 's'} uploaded and added to this workspace.`, localUploadSelection:(count,size)=>`${count} file${count === 1 ? '' : 's'} · ${size}`, localUploadFile:(index,total,name)=>`File ${index}/${total}: ${name}`, localUploadSkipped:(count)=>`${count} unsupported file${count === 1 ? '' : 's'} skipped.`,
    figureReady:'Ready', figureNeedsData:'Needs data', figureWaitingData:'Import data first', figureUnavailable:'Unavailable', figureAutoSelect:'Matching imported files will be selected', figureMissingDetail:(value)=>`Missing: ${value}`,
    speciesHuman:'Human', speciesMouse:'Mouse', builtInReference:'Built in', userReference:'User annotation', referenceComplete:(release,count)=>`${release}${count ? ` · ${Number(count).toLocaleString('en')} genes` : ''}`, referenceUserAnnotation:(name)=>`Selected ${name} · confirm that its assembly matches`, referenceCoordinatesOnly:'Coordinate plotting is available · gene-name lookup requires a matching GTF/GFF', referenceCatalogUnavailable:'Could not load the reference annotation catalog.',
    dialogueApi:'Interpretation mode', connectAi:'API settings', memoryOnly:'Temporary', apiKeyPlaceholder:'Enter API Key', show:'Show', hide:'Hide',
    loadingConfig:'Loading configuration…', keySecretHint:'The key stays in memory and is cleared on restart.', backToWorkflows:'Back to workflows',
    connectUse:'Connect and use', disconnect:'Disconnect and clear', startHic:'Single Hi-C file', dataSource:'Data source', load:'Import source', importedSources:'Imported data sources', sessionOnlySources:'Select the sources to combine for this build.', activeSource:'Current', switchSource:'Switch', includedSource:'Included', excludedSource:'Not included', refreshSource:'Refresh', removeSource:'Remove', sourceCount:(n)=>`${n} source${n === 1 ? '' : 's'}`, sourceSelectionCount:(selected,total)=>`${selected}/${total} included`, sourceMeta:(hic, files)=>`${hic} Hi-C · ${files} file${files === 1 ? '' : 's'}`, sourceSwitched:(name)=>`Switched to ${name}`, sourceIncluded:(name,n)=>`Included ${name}; ${n} sources are now combined`, sourceExcluded:(name)=>`Paused ${name}`, sourceImported:(name)=>`Imported ${name}`, sourceRefreshed:(name)=>`Refreshed ${name}`, sourceRemoved:(name)=>`Removed ${name} from this page (files on disk were not deleted)`, noSourceSelected:'Include at least one source in Import / manage data.', combinedSourceSummary:(sources,hic,tracks,files)=>`Combined ${sources} source${sources === 1 ? '' : 's'} · ${hic} Hi-C · ${tracks} track/annotation file${tracks === 1 ? '' : 's'} · ${files} files total`, workspaceStatus:'Current workspace', dataWorkspaceEmpty:'No data imported', dataWorkspaceEmptyHint:'Import a .cool/.mcool file or experiment directory to begin.', dataWorkspaceReady:(included,total)=>included === total ? `${included} data source${included === 1 ? '' : 's'} ready` : `${included}/${total} sources included`, dataWorkspaceReadyHint:(hic,tracks,files)=>`${hic} Hi-C · ${tracks} track/annotation · ${files} files`, manageData:'Import / manage data', dialogueSettings:'Chat settings', dialogueSettingsTitle:'Chat interpretation', dialogueSettingsHint:'Choose an interpretation mode or connect OpenAI / DeepSeek.', importDataTitle:'Import and manage data', importDataHint:'Add sources, set the figure region, and manage inputs for this workspace.', close:'Close', done:'Done', figureType:'Figure type', figureGenerate:'Figure & build', figureGenerateHint:'Choose the figure first; use the files below to fine-tune its inputs.', figureGenerateCompactHint:'Choose a figure, confirm its inputs, and build.', selectedFigure:'Current figure', selectFigureType:'Choose a figure type', figureSelection:'Choose a figure', figureSelectionHint:'Choose a basic figure or open an advanced CFIZZ workflow below.', directFigures:'Basic figures', figureRequires:(value)=>`Requires ${value}`, inputDetails:'Figure inputs & resolution', inputDetailsHint:'Expand only when you need to adjust files or shared resolution.', advanced:'Advanced', applyCurrent:'Apply to current figure', vectorPreview:'Crisp SVG preview', rasterPreview:'PNG preview',
    scanDataset:'Experiment directory', scanDirectory:'Scan directory', resolutionChoice:'Shared resolution', resolutionAuto:'Automatic', targetGene:'Gene or region (e.g. FOXJ1 or chr1:1-2Mb)', drawingRegion:'Figure region', regionAuto:'Auto recommend', regionManual:'Specify region', referenceGenome:'Reference annotation', regionAutoPlaceholder:'Recommended from the figure type and selected files', regionManualPlaceholder:'Enter a gene or range, e.g. MYC or chr1:25-45Mb', regionAutoWaiting:'Import data and choose a figure to see the expected region.', regionManualWaiting:'The region will be validated after data is imported.', regionEmpty:'Enter a gene or genomic range.', regionInvalid:'Invalid range. Use a format such as chr1:25-45Mb.', regionPreviewing:'Calculating the expected figure region…', regionNeedsInputs:(missing)=>`The expected region will appear when the current figure has its required inputs (missing: ${missing}).`, requiredInput:'required input', regionManualExpected:(input,region)=>`“${input}” resolves to ${region}; this region will be used.`, regionAutoExpected:(region)=>`Expected region: ${region} · Recommended from the current figure and selected files.`, regionPreviewUnavailable:'The expected region is not available yet.', saddleGenomeWide:'Compartment Saddle is a genome-wide aggregate and does not use a local viewport. Its resolution follows the selected E1 table automatically.', saddleGenomeWideShort:'Genome-wide aggregate; no region required', specifyRegion:'Specify figure region', humanHg38:'Built in · hg38 / GRCh38', selectFigure:'Choose a figure type, then build', addOverlays:'Add TAD / Loop overlays', confirmPairing:'I confirm these sample pairings', sampleName:'Sample name', detectedRole:'Data role',
    authorizationTitle:'New directory permission required', authorizationMessage:(path)=>`“${path}” is not authorized yet. Existing imports remain available; after permission is granted, this directory will be scanned automatically.`, authorizationFailed:(message)=>`Authorization did not complete: ${message}`, authorizationDismiss:'Not now', authorizeRetry:'Authorize and rescan', authorizing:'Authorizing…', buildSelected:'Build figure', buildMultiomics:'Build default integrated figure',
    loadingTypes:'Loading figure types…', serverAuth:'', datasetHint:'Local files are uploaded to the server and identified automatically; existing server directories can also be used.', dataPathPlaceholder:'/data/sample.mcool or /data/case1', datasetPathPlaceholder:'E:\\project\\case1 or /data/case1', combinedWorkflows:'', combinedWorkflowsHint:'', workflowCatalog:'More CFIZZ workflows', useWorkflow:'Choose files', missingData:'Add data', workflowNeeds:'Needs', selectAll:'Select all', clearAll:'Clear', selectRecommended:'Recommended', workflowInputs:'Choose files for this workflow', buildWorkflow:'Build', addTracks:'Add tracks to current figure', addingTracks:'Adding tracks', trackAlreadyPresent:'The selected tracks are already in the current figure; nothing to add.', tracksNotIncluded:'The selected CFIZZ renderer has no integrated track panel; this build will contain Hi-C only, while the checked tracks remain available in the session.', uploadSupplement:'Upload supporting files', uploading:'Uploading supporting files…', uploadDone:'Uploaded; rescanning…', loadFigureFirst:'Load a Hi-C file or scan a data directory.', workflowQueued:'Workflow request submitted; current inputs will be reused and missing data will be reported.', workflowBuilding:'Building a figure from the selected data…', workflowCreated:'Figure created from the selected data. You can continue editing it in chat.',
    welcomeMessage:'CFIZZ Agent is ready. Import experimental data or load the demo; I will use the selected files, available visualizations, and recent dialogue to help build and refine the figure.',
    chatPlaceholder:'Describe a figure to create, or a region, track, or style to adjust…', sendDraw:'Send', enterHint:'Enter to send · Shift+Enter for a new line', currentFigure:'CURRENT FIGURE', noFigure:'No figure loaded',
    history:'History', startConversation:'No figure generated', emptyHint:'Import data or load the demo; the current figure and version history will appear here.', previewSize:'Preview size', fitWindow:'Fit width',
    versionHistory:'Version history', historyHint:'Select a version to restore and render it again', region:'Region', resolution:'Resolution', version:'Version', download:'Download',
    checking:'Checking', localRules:'Local rules', unknownStatus:'Unknown status', waiting:'Waiting', rendering:'Generating figure', queued:'Waiting for renderer', drawing:'Rendering figure', cancelling:'Cancelling', cancelled:'Build cancelled', cancelRender:'Cancel build', stoppingRender:'Stopping the render process…',
    completed:'Figure ready', failed:'Render failed', elapsed:(n)=>`${n} elapsed`, estimatedProgress:(n)=>`Est. ${n}%`, eta:(value)=>`About ${value} remaining`, etaQueued:(value)=>`About ${value} to completion`, etaCalculating:'Estimating time remaining', etaOverrun:'Past the initial estimate; still running', preparing:'Preparing data and plotting parameters…', current:'Current', figureEdit:'Figure edit', extraInput:' (additional input required)', tracksExcluded:'(checked tracks not included)'
  }
};
function t(key, ...args) { const value = messages[state.language]?.[key] ?? messages['zh-CN'][key] ?? key; return typeof value === 'function' ? value(...args) : value; }
function referenceBuildLabel(reference) {
  return `${t('builtInReference')} · ${reference.id} / ${reference.assembly}`;
}
function userReferenceAnnotations() {
  return (state.datasetScan?.scan?.files || []).filter(file => file.usable && file.role === 'gene_annotation');
}
function selectedReferenceOption() {
  return $('referenceBuild')?.selectedOptions?.[0] || null;
}
function selectedReferenceBuild() {
  const option = selectedReferenceOption();
  return option?.dataset.referenceBuild || (String(option?.value || '').replace(/^builtin:/, '') || 'hg38');
}
function selectedReferenceAnnotationPath() {
  return selectedReferenceOption()?.dataset.annotationPath || '';
}
function checkedReferenceAnnotationPath() {
  const selectedPaths = new Set(selectedDatasetPaths().map(datasetPathKey));
  return userReferenceAnnotations().find(file => selectedPaths.has(datasetPathKey(file.path)))?.path || '';
}
function updateReferenceBuildStatus() {
  const build = selectedReferenceBuild();
  const selected = state.referenceBuilds.find(item => item.id === build);
  const status = $('referenceBuildStatus');
  if (!status) return;
  const annotationPath = selectedReferenceAnnotationPath();
  const userAnnotation = userReferenceAnnotations().find(file => datasetPathKey(file.path) === datasetPathKey(annotationPath));
  const control = status.closest('.reference-build-control');
  control?.classList.toggle('using-user-annotation', Boolean(userAnnotation));
  if (userAnnotation) {
    status.textContent = t('referenceUserAnnotation', userAnnotation.name || userAnnotation.path);
    status.className = 'reference-build-status complete';
    return;
  }
  if (!selected) {
    status.textContent = state.referenceBuilds.length ? '' : t('referenceCatalogUnavailable');
    status.className = 'reference-build-status limited';
    return;
  }
  status.textContent = selected.complete
    ? t('referenceComplete', selected.annotation_release || selected.annotation || selected.assembly, selected.gene_count)
    : t('referenceCoordinatesOnly');
  status.className = `reference-build-status ${selected.complete ? 'complete' : 'limited'}`;
}
function renderReferenceBuilds(preferredAnnotationPath='') {
  const select = $('referenceBuild');
  if (!select || !state.referenceBuilds.length) { updateReferenceBuildStatus(); return; }
  const previousBuild = selectedReferenceBuild();
  const previousAnnotation = selectedReferenceAnnotationPath();
  const hasPicker = Boolean($('datasetFiles')?.querySelector('.dataset-file-picker'));
  const checkedAnnotation = checkedReferenceAnnotationPath();
  select.replaceChildren();
  for (const reference of state.referenceBuilds) {
    const option = document.createElement('option');
    option.value = `builtin:${reference.id}`;
    option.dataset.referenceBuild = reference.id;
    option.textContent = referenceBuildLabel(reference);
    option.title = reference.annotation || '';
    select.appendChild(option);
  }
  for (const [index, annotation] of userReferenceAnnotations().entries()) {
    const option = document.createElement('option');
    option.value = `user:${index}`;
    option.dataset.referenceBuild = state.referenceBuilds.some(item => item.id === previousBuild) ? previousBuild : state.referenceBuilds[0].id;
    option.dataset.annotationPath = annotation.path;
    option.textContent = `${t('userReference')} · ${annotation.name}`;
    option.title = annotation.path;
    select.appendChild(option);
  }
  const wantedAnnotation = preferredAnnotationPath || checkedAnnotation || (!hasPicker ? previousAnnotation : '');
  const annotationOption = [...select.options].find(option => (
    wantedAnnotation && datasetPathKey(option.dataset.annotationPath) === datasetPathKey(wantedAnnotation)
  ));
  const buildOption = [...select.options].find(option => !option.dataset.annotationPath && option.dataset.referenceBuild === previousBuild);
  select.value = (annotationOption || buildOption || select.options[0]).value;
  updateReferenceBuildStatus();
}
function syncReferenceChoiceFromFiles() {
  const select = $('referenceBuild');
  if (!select) return;
  const checkedAnnotation = checkedReferenceAnnotationPath();
  const option = [...select.options].find(item => (
    checkedAnnotation && datasetPathKey(item.dataset.annotationPath) === datasetPathKey(checkedAnnotation)
  ));
  if (option) select.value = option.value;
  else if (!checkedAnnotation && selectedReferenceAnnotationPath()) {
    const builtIn = [...select.options].find(item => !item.dataset.annotationPath && item.dataset.referenceBuild === selectedReferenceBuild());
    if (builtIn) select.value = builtIn.value;
  }
  updateReferenceBuildStatus();
}
function applyReferenceAnnotationChoice(annotationPath='') {
  const wanted = datasetPathKey(annotationPath);
  for (const input of document.querySelectorAll('#datasetFiles input[data-dataset-path]')) {
    const file = datasetFileByPath(input.dataset.datasetPath);
    if (file?.role === 'gene_annotation') input.checked = Boolean(wanted && datasetPathKey(file.path) === wanted);
  }
  updateDatasetSelectionSummary();
}
async function loadReferenceBuilds() {
  try {
    const payload = await api('/api/references');
    state.referenceBuilds = Array.isArray(payload.references) ? payload.references : [];
    renderReferenceBuilds();
  } catch (_) {
    updateReferenceBuildStatus();
  }
}
function applyLanguage(language) {
  const previousLanguage = state.language;
  state.language = language;
  localStorage.setItem('cfizz-language', language);
  document.documentElement.lang = language;
  $('languageSelect').value = language;
  document.querySelectorAll('[data-i18n]').forEach(node => { node.textContent = t(node.dataset.i18n); });
  document.querySelectorAll('[data-i18n-placeholder]').forEach(node => { node.placeholder = t(node.dataset.i18nPlaceholder); });
  document.querySelectorAll('[data-i18n-aria]').forEach(node => { node.setAttribute('aria-label', t(node.dataset.i18nAria)); });
  if (!state.session) $('figureTitle').textContent = t('noFigure');
  if (!state.activeJob && $('renderOverlay').hidden) {
    const status = $('statusText').parentElement.classList;
    const key = status.contains('failed') ? 'failed' : status.contains('cancelled') ? 'cancelled'
      : hasCurrentPreview() ? 'completed' : 'waiting';
    $('statusText').textContent = t(key);
  }
  renderOmittedTracks(state.session?.spec);
  if (state.planners.length) applyPlannerCatalog({providers:state.planners, default_provider:state.provider}, state.provider);
  else updatePlannerDisplay();
  if (state.figureTypes.length) loadFigureTypes();
  if (state.referenceBuilds.length) renderReferenceBuilds();
  if (state.datasetSources.length) renderCombinedDatasetWorkspace(null, false);
  else {
    renderDatasetSourceShelf();
    if (state.datasetScan) updateDatasetSelectionSummary();
  }
  if (state.datasetScan && (!state.sessionId || isDraftSession())) {
    $('applyFigureType').disabled = true;
    $('applyFigureType').hidden = true;
    $('applyFigureType').textContent = t('selectFigure');
  }
  if (hasCurrentPreview() && !$('statusText').parentElement.matches('.failed,.cancelled') && !$('previewQuality').hidden && ['png', 'svg'].includes($('figureImage').dataset.previewFormat)) $('previewQuality').textContent = `${t($('figureImage').dataset.previewFormat === 'svg' ? 'vectorPreview' : 'rasterPreview')} · ${state.previewVersionId || '—'}`;
  if (state.session) {
    updateHistory(state.session.history || []);
    const spec = state.session.spec;
    if (spec.analysis?.resolution === 'auto') $('resolutionLabel').textContent = t('resolutionAuto');
    const titleType = state.figureTypes.find(item => Object.values(item.label_i18n || {}).includes(spec.title));
    $('figureTitle').textContent = spec.metadata?.draft ? t('noFigure') : titleType ? contextFigureLabel(titleType) : spec.title;
    if (!isDraftSession()) loadLayoutControls(state.session.session_id, state.session.version_id);
  }
  updateDatasetRegionControl();
  syncFigureTypeTrigger();
  if (state.activeJobInfo) updateRenderProgress(state.activeJobInfo);
  renderWorkspaceContext();
  if (previousLanguage !== language && $('messages')?.querySelector('.message.user')) addMessage('system', t('historyLanguageNote'), 'ui:language');
}

function syncFigureTypeTrigger() {
  const select = $('figureTypeSelect');
  const label = $('figureTypeButtonLabel');
  const meta = $('figureTypeButtonMeta');
  if (!select || !label || !meta) return;
  const item = currentFigureTypeItem();
  label.textContent = select.selectedOptions[0]?.textContent || t('selectFigureType');
  meta.textContent = item
    ? t('figureRequires', figureRequirementText(item))
    : (state.language === 'en' ? 'Choose a visualization to start building' : '选择图形后开始生成');
  syncFigureTypeChoices();
}

function plannerRouteLabel(planner) {
  if (!planner) return '';
  if (planner.startsWith('deepseek:')) return 'AI · DeepSeek';
  if (planner.startsWith('openai:')) return 'AI · OpenAI';
  if (planner.startsWith('rules-fallback:')) return state.language === 'en' ? 'Local fallback' : '本地回退';
  if (planner.startsWith('reference:')) return state.language === 'en' ? 'Reference database' : '参考数据库';
  if (planner.startsWith('data:')) return state.language === 'en' ? 'Local data' : '本地数据';
  if (planner.startsWith('ui:')) return state.language === 'en' ? 'Direct action' : '界面操作';
  if (planner === 'rules' || planner.startsWith('rules:')) return t('localRules');
  if (planner.startsWith('chat:')) return state.language === 'en' ? 'Workflow' : '绘图流程';
  if (planner.startsWith('system:')) return state.language === 'en' ? 'System' : '系统';
  return planner.includes(':') ? 'AI' : '';
}
function usageText(usage) {
  const en = state.language === 'en';
  const number = value => value == null ? '—' : value.toLocaleString();
  if (!usage.used_ai && !usage.api_calls) return (en ? 'Local' : '本地操作') + ' · 0 tokens';
  const provider = {deepseek:'DeepSeek', openai:'OpenAI'}[usage.provider] || usage.provider || '';
  const label = [provider, usage.model].filter(Boolean).join(' · ');
  const parts = [];
  if (label) parts.push(label);
  if (usage.usage_available) {
    parts.push(number(usage.total_tokens) + ' tokens');
    parts.push((en ? 'Input ' : '输入 ') + number(usage.prompt_tokens));
    parts.push((en ? 'Output ' : '输出 ') + number(usage.completion_tokens));
    if (usage.cached_tokens != null) parts.push((en ? 'Cached ' : '缓存 ') + number(usage.cached_tokens));
    if (!usage.usage_complete) parts.push(en ? 'Partial usage' : '用量不完整');
  } else parts.push(en ? 'Usage unavailable' : '未返回用量');
  if (usage.api_calls > 1) parts.push(usage.api_calls + (en ? ' calls' : ' 次调用'));
  if (usage.fallback_to_local) parts.push(en ? 'Local fallback' : '已回退本地');
  return parts.join(' · ');
}

async function loadSessionUsage() {
  const sid = state.sessionId;
  const en = state.language === 'en';
  const panel = $('usageDetails');
  const link = $('usageDownload');
  link.hidden = true;
  panel.textContent = en ? 'Loading…' : '读取中…';
  if (!sid) { panel.textContent = en ? 'No session' : '暂无会话'; return; }
  try {
    const data = await api('/api/sessions/' + encodeURIComponent(sid) + '/usage');
    if (state.sessionId !== sid) return;
    panel.replaceChildren();
    function line(text, tag='div') {
      const node = document.createElement(tag);
      node.textContent = text;
      panel.appendChild(node);
    }
    line(usageText(data.totals), 'strong');
    for (const row of data.by_model) {
      if (row.model) line(usageText(row));
    }
    line(en ? 'Recent actions' : '最近操作', 'strong');
    const labels = {chat_edit:'对话', new_figure:'新建图', blank:'空白会话', demo:'示例', ui_patch:'参数调整',
      ui_parameter:'参数调整', render:'渲染', restore:'恢复版本', undo:'撤销', redo:'重做', workflow:'绘图流程',
      overlays:'叠加', add_tracks:'添加轨道', upload:'上传', export:'导出', scan:'扫描文件', authorize:'授权数据源', cancel:'取消', create_session:'创建会话'};
    for (const row of data.turns.slice(-5).reverse()) {
      const kind = en ? row.operation_kind.replaceAll('_',' ') : labels[row.operation_kind] || row.operation_kind;
      line(row.timestamp_start.slice(11,19) + ' · ' + kind + ' · ' + usageText(row));
    }
    link.href = '/api/usage/export.csv?session_id=' + encodeURIComponent(sid);
    link.hidden = false;
  } catch (_) {
    panel.textContent = en ? 'Usage unavailable' : '暂时无法读取用量';
  }
}

function addMessage(role, text, planner='', usage=[]) {
  const item = document.createElement('article');
  item.className = `message ${role}`;
  item.innerHTML = `<span>${role === 'user' ? 'You' : role === 'system' ? 'Workspace update' : 'Agent'}</span><p></p>`;
  const route = plannerRouteLabel(planner);
  if (role === 'system') item.querySelector('span').textContent = state.language === 'en' ? 'Workspace update' : '工作区操作';
  else if (role !== 'user' && route) item.querySelector('span').textContent = `Agent · ${route}`;
  item.querySelector('p').textContent = text;
  if (role !== 'user' && (text.length > 320 || text.split('\n').length > 7)) {
    item.classList.add('message-collapsed');
    const toggle = document.createElement('button');
    toggle.type = 'button';
    toggle.className = 'message-expand';
    toggle.setAttribute('aria-expanded', 'false');
    toggle.textContent = state.language === 'en' ? 'Show full reply' : '展开完整回复';
    toggle.addEventListener('click', () => {
      const expanded = item.classList.toggle('message-expanded');
      toggle.setAttribute('aria-expanded', String(expanded));
      toggle.textContent = state.language === 'en'
        ? (expanded ? 'Collapse reply' : 'Show full reply')
        : (expanded ? '收起回复' : '展开完整回复');
    });
    item.appendChild(toggle);
  }
  for (const row of usage.filter(Boolean)) {
    const detail = document.createElement('small');
    detail.className = 'message-usage';
    detail.textContent = usageText(row);
    item.appendChild(detail);
  }
  $('messages').appendChild(item);
  $('messages').scrollTop = $('messages').scrollHeight;
}
function switchSidebar(panel) {
  const chatting = panel === 'chat';
  $('chatPanel').hidden = !chatting;
  $('settingsPanel').hidden = chatting;
  $('chatTab').classList.toggle('active', chatting);
  $('settingsTab').classList.toggle('active', !chatting);
  $('chatTab').setAttribute('aria-selected', String(chatting));
  $('settingsTab').setAttribute('aria-selected', String(!chatting));
}
function formatJobDuration(seconds) {
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  if (total < 60) return state.language === 'en' ? `${total}s` : `${total} 秒`;
  const minutes = Math.floor(total / 60);
  const remainder = total % 60;
  if (!remainder) return state.language === 'en' ? `${minutes}m` : `${minutes} 分钟`;
  return state.language === 'en' ? `${minutes}m ${remainder}s` : `${minutes} 分 ${remainder} 秒`;
}
function renderStageText(stage) {
  const labels = state.language === 'en' ? {
    waiting_oe:'Waiting for a shared calculation', starting_oe:'Starting O/E calculation',
    reading_oe:'Reading chromosome contacts', computing_expected:'Computing expected contacts',
    normalizing_oe:'Normalizing contacts', writing_oe:'Writing O/E matrix',
    verifying_oe:'Verifying O/E cache', cached_oe:'Reusing O/E matrix', ready_oe:'O/E matrix ready',
    queued:'Queued', starting_worker:'Starting renderer', validating_inputs:'Checking inputs', loading_renderer:'Preparing CFIZZ', preparing_oe:'Preparing O/E matrices', reading_and_rendering:'Reading data and rendering', running_analysis:'Running analysis', aggregating_contacts:'Aggregating genome-wide contacts', verifying_outputs:'Checking output files', publishing_artifacts:'Publishing the figure', cancelling:'Stopping calculation', cancelled:'Cancelled', completed:'Complete', failed:'Failed'
  } : {
    waiting_oe:'等待共享计算完成', starting_oe:'启动 O/E 计算',
    reading_oe:'读取染色体接触矩阵', computing_expected:'计算期望接触频率',
    normalizing_oe:'计算 O/E 比值', writing_oe:'写入 O/E 矩阵',
    verifying_oe:'校验 O/E 缓存', cached_oe:'复用 O/E 缓存', ready_oe:'O/E 矩阵已就绪',
    queued:'等待绘图资源', starting_worker:'启动绘图进程', validating_inputs:'检查输入数据', loading_renderer:'准备 CFIZZ 绘图器', preparing_oe:'检查 O/E 缓存', reading_and_rendering:'读取数据并绘图', running_analysis:'执行分析计算', aggregating_contacts:'聚合全基因组接触', verifying_outputs:'检查输出文件', publishing_artifacts:'发布绘图结果', cancelling:'停止计算进程', cancelled:'已取消', completed:'已完成', failed:'生成失败'
  };
  return labels[stage] || (state.language === 'en' ? 'Processing' : '处理中');
}
function renderStageDetail(stage, job={}) {
  const queuedPosition = Math.max(0, Number(job.queue_position) || 0);
  const details = state.language === 'en' ? {
    queued: queuedPosition > 1 ? `${queuedPosition - 1} task(s) are ahead of this build.` : 'The task will start as soon as the renderer is free.',
    starting_worker:'Creating an isolated process so this build can be cancelled safely.',
    validating_inputs:'Checking file access, sample pairing, region, and resolution.',
    preparing_oe:'Checking for a matching chromosome, resolution and balancing mode.',
    waiting_oe:'Another job is preparing this matrix. Its result will be reused.',
    starting_oe:'No matching cache entry. Starting a calculation for this chromosome only.',
    reading_oe:'Reading the selected chromosome. A local copy can speed up access on shared drives.',
    computing_expected:'Averaging valid contacts at each genomic distance.',
    normalizing_oe:'Dividing observed contacts by the expected values.',
    writing_oe:'Saving the matrix and its metadata.',
    verifying_oe:'Checking matrix dimensions and file integrity.',
    cached_oe:'Using a verified matrix from a previous calculation.',
    ready_oe:'The verified matrix can be reused for other regions on this chromosome.',
    loading_renderer:'Loading the selected CFIZZ workflow and plotting dependencies.',
    reading_and_rendering:'Reading the selected matrix region, laying out panels, and exporting the figure.',
    running_analysis:'Computing the selected analysis, then composing and exporting its panels.',
    aggregating_contacts:'Scanning genome-wide contacts at the E1 resolution and building the Saddle matrix.',
    verifying_outputs:'The calculation has finished; checking SVG, PNG, and PDF outputs.',
    publishing_artifacts:'Moving complete files into the current figure version.',
    cancelling:'Stopping this build and its child analysis processes.',
  } : {
    queued: queuedPosition > 1 ? `前面还有 ${queuedPosition - 1} 个绘图任务。` : '绘图器空闲后会立即开始。',
    starting_worker:'正在创建独立绘图进程，便于安全取消本次任务。',
    validating_inputs:'正在检查文件权限、样本配对、绘图区域和分辨率。',
    preparing_oe:'正在核对缓存的染色体、分辨率和平衡设置。',
    waiting_oe:'另一个任务正在准备同一份矩阵，完成后将直接复用。',
    starting_oe:'未找到匹配的缓存，开始计算所选染色体。',
    reading_oe:'仅读取所选染色体。共享盘读数较慢时，可将数据复制到本地磁盘后再绘图。',
    computing_expected:'正在按基因组距离计算有效接触频率的均值。',
    normalizing_oe:'正在用观测接触频率除以对应距离的期望值。',
    writing_oe:'正在保存矩阵和计算参数。',
    verifying_oe:'正在检查矩阵尺寸和文件完整性。',
    cached_oe:'已找到校验通过的矩阵，直接复用上次计算结果。',
    ready_oe:'矩阵已通过校验，同一染色体的其他区域可以复用。',
    loading_renderer:'正在加载所选 CFIZZ 工作流及绘图依赖。',
    reading_and_rendering:'正在读取所选矩阵区域、排列面板并导出图片。',
    running_analysis:'正在执行所选分析，然后组合面板并导出图片。',
    aggregating_contacts:'正在按 E1 分辨率遍历全基因组接触并计算 Saddle 矩阵。',
    verifying_outputs:'计算已经结束，正在检查 SVG、PNG 和 PDF 文件。',
    publishing_artifacts:'正在将完整产物发布到当前图形版本。',
    cancelling:'正在终止本次绘图及其子分析进程。',
  };
  const message = details[stage] || t('preparing');
  if (!job.n_files || !['starting_worker', 'validating_inputs', 'preparing_oe'].includes(stage)) return message;
  const counts = state.language === 'en'
    ? `${job.n_files} files · ${job.n_tracks} tracks`
    : `${job.n_files} 个文件 · ${job.n_tracks} 条轨道`;
  return message + ' ' + counts + (Number(job.resolution) ? ' · ' + formatBp(job.resolution) + ' bp' : '');
}
function updateRenderClock() {
  const info = state.activeJobInfo;
  const started = Number(state.renderStartedAt) || Date.now();
  const elapsed = Math.max(0, Math.floor((Date.now() - started) / 1000));
  $('renderElapsed').textContent = t('elapsed', formatJobDuration(elapsed));
  if (!info) {
    $('renderEta').textContent = state.language === 'en'
      ? 'Time estimate available after submission' : '任务提交后估算剩余时间';
    return;
  }
  if (info.status === 'cancelling') {
    $('renderEta').textContent = t('stoppingRender');
    return;
  }
  const receivedAgo = Math.max(0, (Date.now() - Number(info.receivedAt || Date.now())) / 1000);
  if (info.oe_chrom && info.status === 'running' && info.stage) {
    const duration = formatJobDuration((Number(info.stage_elapsed_seconds) || 0) + receivedAgo);
    $('renderStage').textContent = [renderStageText(info.stage), info.oe_chrom, duration].join(' · ');
  }
  const hasRemainingEstimate = info.estimated_remaining_seconds !== null
    && info.estimated_remaining_seconds !== undefined
    && Number.isFinite(Number(info.estimated_remaining_seconds));
  const remaining = hasRemainingEstimate
    ? Math.max(0, Number(info.estimated_remaining_seconds) - receivedAgo)
    : null;
  if (remaining !== null && remaining > 0) {
    $('renderEta').textContent = t(info.status === 'queued' ? 'etaQueued' : 'eta', formatJobDuration(remaining));
  } else if (info.status === 'running' && Number(info.estimated_total_seconds) > 0 && elapsed >= Number(info.estimated_total_seconds)) {
    $('renderEta').textContent = info.oe_chrom
      ? (state.language === 'en' ? 'Re-estimating after this step' : '本阶段结束后重新估算')
      : t('etaOverrun');
  } else {
    $('renderEta').textContent = t('etaCalculating');
  }
}
function updateRenderProgress(job) {
  if (!job) return;
  state.activeJobInfo = {...job, receivedAt:Date.now()};
  if (job.started_at) {
    const started = Date.parse(job.started_at);
    if (Number.isFinite(started)) state.renderStartedAt = started;
  }
  const progress = Math.max(0, Math.min(100, Math.round(Number(job.progress) || 0)));
  const track = $('renderProgressTrack');
  const pending = job.status === 'queued' || !progress;
  track.classList.toggle('indeterminate', pending);
  if (pending) track.removeAttribute('aria-valuenow');
  else track.setAttribute('aria-valuenow', String(progress));
  $('renderProgressBar').style.width = pending ? '' : `${progress}%`;
  $('renderProgressText').textContent = pending ? '' : t('estimatedProgress', progress);
  $('renderStage').textContent = renderStageText(job.stage || job.status);
  $('renderDetail').textContent = renderStageDetail(job.stage || job.status, job);
  const cancelButton = $('cancelRender');
  cancelButton.hidden = !job.cancellable;
  cancelButton.disabled = job.status === 'cancelling';
  cancelButton.textContent = job.status === 'cancelling' ? t('cancelling') : t('cancelRender');
  updateRenderClock();
}
function setStatus(text, kind='', detail='') {
  $('statusText').textContent = text;
  $('statusText').parentElement.className = `status ${kind}`;
  const running = kind === 'running';
  $('renderOverlay').hidden = !running;
  if (running) {
    if (!state.activeJob) {
      state.activeJobInfo = null;
      $('renderStage').textContent = state.language === 'en' ? 'Preparing request' : '准备提交任务';
      $('renderProgressTrack').classList.add('indeterminate');
      $('renderProgressTrack').removeAttribute('aria-valuenow');
      $('renderProgressBar').style.width = '';
      $('renderProgressText').textContent = '';
      $('cancelRender').hidden = true;
    }
    $('renderTitle').textContent = text;
    $('renderDetail').textContent = detail || t('preparing');
    if (!state.renderStartedAt) state.renderStartedAt = Date.now();
    clearInterval(state.renderTimer);
    updateRenderClock(); state.renderTimer = setInterval(updateRenderClock, 1000);
  } else {
    clearInterval(state.renderTimer); state.renderTimer = null; state.renderStartedAt = null;
  }
}
function isDraftSession() {
  return Boolean(state.session?.spec?.metadata?.draft);
}
function matchesRevision(item, session) {
  return item.session_id === session?.session_id && item.version_id === session?.version_id
    && (!item.spec_hash || !session.spec_hash || item.spec_hash === session.spec_hash);
}
function hasCurrentPreview() {
  return Boolean(state.previewVersionId && state.previewSessionId === state.session?.session_id
    && state.previewVersionId === state.session?.version_id
    && ((!$('figureImage').hidden && $('figureImage').getAttribute('src')) || $('pdfOnlyLink')));
}
function clearFigurePreview() {
  $('pdfOnlyLink')?.remove();
  $('figureImage').removeAttribute('src');
  $('figureImage').hidden = true;
  $('figurePreviewFrame').hidden = true;
  $('figureZoomControl').hidden = true;
  $('emptyState').hidden = false;
  $('canvas').classList.add('empty');
  $('previewQuality').hidden = true;
  for (const id of ['svgDownload', 'pngDownload', 'pdfDownload']) {
    $(id).href = '#';
    $(id).classList.add('disabled');
  }
  state.previewSessionId = null;
  state.previewVersionId = null;
  state.previewSpecHash = null;
  if (!state.activeJob && $('renderOverlay').hidden) setStatus(t('waiting'));
}
function setChatEnabled(enabled=true) {
  $('chatInput').disabled = !enabled;
  $('chatForm').querySelector('button').disabled = !enabled;
}
function formatBp(value) { return value >= 1e6 ? `${(value/1e6).toFixed(2)}M` : value >= 1e3 ? `${(value/1e3).toFixed(0)}k` : String(value); }
function omittedTrackNotice(labels) {
  return state.language === 'en'
    ? `This figure omits ${labels.join(', ')}. Choose Integrated Hi-C multi-omics view to include these tracks.`
    : `该图不显示以下轨道：${labels.join('、')}。需要同时显示时，请选择 Hi-C 多组学整合图。`;
}
function renderOmittedTracks(spec) {
  const labels = spec?.metadata?.unrendered_track_labels || [];
  const notice = $('omittedTracks');
  const messages = labels.length ? [omittedTrackNotice(labels)] : [];
  if (spec?.analysis?.mask_diagonal && supportsDiagonalMask(spec)) {
    messages.push(state.language === 'en'
      ? 'The main diagonal and 2 bins on each side are masked. Turn off masking in Layout to see the original values.'
      : '已遮罩主对角线及两侧各 2 个 bin。可在“版式与比较”取消遮罩，查看原始信号。');
  }
  notice.hidden = !messages.length;
  notice.textContent = messages.join(' ');
}
function supportsDiagonalMask(spec) {
  if (['loop_multi', 'loop_diff_region'].includes(spec.figure_type)) return true;
  return spec.figure_type === 'loop_heatmap' && spec.panels.flatMap(panel => panel.layers)
    .filter(layer => layer.kind === 'hic' && layer.visible !== false).length <= 1;
}
function updateSession(payload) {
  renderOmittedTracks(payload.spec);
  if (state.previewVersionId && (
    state.previewSessionId !== payload.session_id || state.previewVersionId !== payload.version_id
    || (state.previewSpecHash && payload.spec_hash && state.previewSpecHash !== payload.spec_hash)
  )) clearFigurePreview();
  if (state.session?.session_id !== payload.session_id || state.session?.version_id !== payload.version_id) {
    state.pendingPairing = null;
  }
  state.session = payload;
  const spec = payload.spec;
  const draft = Boolean((spec.metadata || {}).draft);
  const archived = Boolean(payload.archived_artifact_urls);
  if (archived) {
    const en = state.language === 'en';
    const urls = payload.archived_artifact_urls;
    if (urls.length) displayArtifacts(payload, urls);
    setStatus(en ? 'Archived version' : '历史版本', '', urls.length
      ? (en ? 'Showing the saved figure.' : '正在显示已保存的图形。')
      : (en ? 'No saved figure is available.' : '此版本没有已保存的图形。'));
  }
  const titleType = state.figureTypes.find(item => Object.values(item.label_i18n || {}).includes(spec.title));
  $('figureTitle').textContent = spec.metadata?.draft ? t('noFigure') : titleType ? contextFigureLabel(titleType) : spec.title;
  $('regionLabel').textContent = spec.figure_type === 'compartment_saddle'
    ? (state.language === 'en' ? 'Genome-wide aggregate' : '全基因组聚合')
    : `${spec.viewport.chrom}:${formatBp(spec.viewport.start)}–${formatBp(spec.viewport.end)}`;
  const resolution = spec.analysis?.resolution;
  $('resolutionLabel').textContent = resolution === 'auto'
    ? (state.language === 'en' ? 'auto' : '自动')
    : `${formatBp(resolution)} bp`;
  $('versionLabel').textContent = payload.version_id;
  $('undoButton').disabled = !payload.can_undo;
  $('redoButton').disabled = !payload.can_redo;
  $('publicationPreset').disabled = draft || archived;
  $('figureSettings').hidden = draft || archived;
  $('addOverlays').hidden = draft || !['tracks_integrated','hic_triangle','hic_triangle_multi'].includes(spec.figure_type);
  if (!draft && !archived) loadLayoutControls(payload.session_id, payload.version_id);
  if (draft) $('figureTypeSelect').value = '';
  else if (spec.figure_type) $('figureTypeSelect').value = spec.figure_type;
  updateFigureTypeHint();
  $('applyFigureType').disabled = draft;
  $('applyFigureType').hidden = draft;
  $('applyFigureType').textContent = draft ? t('selectFigure') : t('applyCurrent');
  setChatEnabled(true);
  updateHistory(payload.history || []);
  if (state.datasetScan) updateDatasetSelectionSummary();
  const managingData = Boolean($('dataDialog')?.open);
  closeDialog('figureTypeDialog');
  if (!managingData) switchSidebar('chat');
  renderWorkspaceContext();
}
function formatHistoryTime(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString(state.language, {month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'});
}
function localizedRevisionSummary(summary) {
  if (state.language !== 'en') return summary || t('figureEdit');
  if (!summary) return t('figureEdit');
  if (summary === '创建图形') return 'Created figure';
  if (summary === '重新绑定工作流数据') return 'Rebound workflow data';
  if (summary === '使用聊天确认的数据生成 CFIZZ 图') return 'Built CFIZZ figure from chat-confirmed data';
  const figureName = label => {
    const item = state.figureTypes.find(value => value.label === label);
    return item ? contextFigureLabel(item) : label;
  };
  if (summary.startsWith('使用所选文件生成 ')) return `Built ${figureName(summary.slice('使用所选文件生成 '.length))} from selected files`;
  if (summary.startsWith('切换到 ')) return `Switched to ${figureName(summary.slice('切换到 '.length))}`;
  return summary;
}
function updateHistory(history) {
  $('historyCount').textContent = String(history.length);
  $('historyButton').disabled = !state.sessionId || history.length === 0;
  const list = $('historyList'); list.replaceChildren();
  for (const revision of [...history].reverse()) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = `history-item${revision.current ? ' current' : ''}`;
    button.disabled = revision.current;
    button.innerHTML = `<span class="version"></span><span class="summary"></span><span class="time"></span>`;
    button.querySelector('.version').textContent = revision.version_id;
    button.querySelector('.summary').textContent = revision.summary_i18n?.[state.language] || localizedRevisionSummary(revision.summary);
    button.querySelector('.time').textContent = formatHistoryTime(revision.created_at);
    button.addEventListener('click', () => restoreVersion(revision.version_id));
    list.appendChild(button);
  }
}
function workflowReadiness(item, selectedPaths=null) {
  if (!item) return {ready:false, missing:state.language === 'en' ? 'Choose a figure type' : '请先选择图类型', issues:[{kind:'figure_type'}]};
  const files = state.datasetScan?.scan?.files || [];
  if (!state.datasetScan || !files.length) {
    return {ready:false, missing:state.language === 'en' ? 'Scan a data directory first' : '请先扫描数据目录', issues:[{kind:'dataset'}]};
  }
  const chosen = new Set((selectedPaths || selectedDatasetPaths()).map(datasetPathKey));
  const selected = files.filter(file => file.usable && chosen.has(datasetPathKey(file.path)));
  const count = role => selected.filter(file => file.role === role && fileSupportsRole(file, role)).length;
  const hicCount = count('hic');
  const missing = [];
  const issues = [];
  const contract = item.input_contract || {};
  const roleRules = contract.roles || {};
  const pairing = contract.pairing || {};
  const anchorCount = count(pairing.anchor_role || 'hic');
  for (const [role, rule] of Object.entries(roleRules)) {
    const multiplier = rule.per_anchor ? anchorCount : 1;
    const minimum = Number(rule.min || 0) * multiplier;
    const maximum = rule.max == null ? null : Number(rule.max) * multiplier;
    const actual = count(role);
    const label = state.language === 'en' ? datasetRoleLabel(role) : (rule.label || datasetRoleLabel(role));
    if (actual < minimum) {
      const deficit = minimum - actual;
      missing.push(state.language === 'en'
        ? `${deficit} ${label} file${deficit === 1 ? '' : 's'}`
        : `${deficit} 个 ${label} 文件`);
      issues.push({kind:'missing_role', role, label, required:minimum, actual, deficit});
    } else if (maximum != null && actual > maximum) {
      missing.push(state.language === 'en'
        ? `at most ${maximum} ${label} file${maximum === 1 ? '' : 's'}`
        : `最多 ${maximum} 个 ${label} 文件`);
      issues.push({kind:'too_many_role', role, label, maximum, actual});
    }
  }
  for (const choice of contract.any_of || []) {
    const actual = (choice.roles || []).reduce((sum, role) => sum + count(role), 0);
    const minimum = Number(choice.min || 1);
    if (actual < minimum) {
      const labels = (choice.roles || []).map(datasetRoleLabel).join(state.language === 'en' ? ', ' : '、');
      missing.push(state.language === 'en' ? `at least ${minimum} of ${labels}` : `从 ${labels} 中至少选择 ${minimum} 个文件`);
      issues.push({kind:'any_of', roles:[...(choice.roles || [])], labels, required:minimum, actual, deficit:minimum - actual});
    }
  }
  const sharedResolutions = selectedCommonResolutions(selectedPaths);
  if (hicCount > 1 && sharedResolutions !== null && !sharedResolutions.length) {
    missing.push(state.language === 'en'
      ? 'the checked Hi-C files must share at least one resolution'
      : '已勾选的 Hi-C 必须至少有一个共同分辨率');
    issues.push({kind:'resolution'});
  }
  return {ready:missing.length === 0, missing:[...new Set(missing)].join(state.language === 'en' ? ', ' : '、'), issues};
}
function updateWorkflowReadiness() {
  document.querySelectorAll('.workflow-item').forEach(row => {
    const item = row.workflowItem;
    if (!item) return;
    // Catalogue rows open an input chooser. Readiness is evaluated against
    // all discovered files here; the workflow-specific chooser performs the
    // authoritative check for the files the user actually selects.
    const allPaths = (state.datasetScan?.scan?.files || []).filter(file => file.usable).map(file => file.path);
    const readiness = workflowReadiness(item, allPaths);
    row.disabled = !state.datasetScan;
    row.classList.toggle('ready', Boolean(state.datasetScan && readiness.ready));
    row.classList.toggle('needs-input', Boolean(state.datasetScan && !readiness.ready));
    row.classList.toggle('no-data', !state.datasetScan);
    const requirement = row.querySelector('.workflow-item-requirement');
    const action = row.querySelector('.workflow-item-action');
    if (requirement) requirement.textContent = readiness.ready
      ? `${t('workflowNeeds')}: ${(item.requires || []).join(state.language === 'en' ? ', ' : '、')}`
      : `${t('workflowNeeds')}: ${readiness.missing}`;
    if (action) action.textContent = readiness.ready ? t('useWorkflow') : t('missingData');
    const description = state.language === 'en' ? contextFigureDescription(item) : `${item.description}。点击后复用当前数据。`;
    row.title = readiness.ready ? description : `${description} ${state.language === 'en' ? `Missing: ${readiness.missing}` : `缺少：${readiness.missing}`}`;
    row.setAttribute('aria-label', `${row.querySelector('strong')?.textContent || contextFigureLabel(item)}. ${requirement?.textContent || ''}. ${action?.textContent || ''}`);
  });
  updateDirectFigureReadiness();
  renderWorkspaceContext();
}

function contextCategoryLabels() {
  return state.language === 'en'
    ? {basic_hic:'Basic Hi-C', comparison:'Comparison', compartment:'Compartment', tad:'TAD', loop:'Loop', tracks:'Multi-omics tracks'}
    : {basic_hic:'基础 Hi-C', comparison:'样本对比', compartment:'Compartment', tad:'TAD', loop:'Loop', tracks:'多组学轨道'};
}

function contextFigureLabel(item) {
  if (state.language !== 'en') return item.label;
  const labels = {
    hic_triangle:'Triangular Hi-C heatmap', hic_square:'Square Hi-C heatmap',
    hic_multi:'Two-sample square Hi-C comparison', hic_triangle_multi:'Two-sample triangular Hi-C comparison',
    compartment:'A/B compartment', compartment_multi:'Multi-sample compartment comparison',
    tad_insulation:'TAD boundary region', tad_multi:'Multi-sample TAD comparison',
    loop_heatmap:'Loop heatmap', loop_integrated:'Integrated loop-annotated heatmap',
    loop_multi:'Multi-sample loop comparison', loop_integrated_multi:'Multi-sample integrated loop comparison',
    tracks_integrated:'Integrated Hi-C multi-omics view', tracks_mixed:'Track-only view',
  };
  return labels[item.id] || item.label;
}
function contextFigureDescription(item) {
  if (state.language !== 'en') return item.description || '';
  const roles = Object.keys(item.input_contract?.roles || {}).map(datasetRoleLabel);
  return `Build ${contextFigureLabel(item)}${roles.length ? ` from ${roles.join(', ')}` : ''}.`;
}

function contextFigureAvailability(item) {
  if (!item?.ready) return {kind:'unavailable', label:state.language === 'en' ? 'Unavailable' : '尚未接入', detail:item ? contextFigureDescription(item) : ''};
  if (!state.datasetScan) return {kind:'missing', label:state.language === 'en' ? 'No data' : '等待数据', detail:state.language === 'en' ? 'Import data to check requirements.' : '导入数据后检查所需输入'};
  const contextPaths = contextSelectedDatasetPaths();
  if (!contextPaths.length) return {kind:'missing', label:state.language === 'en' ? 'Select files' : '请选择文件', detail:state.language === 'en' ? 'Add files to the analysis scope first.' : '请先把需要分析的文件加入选择'};
  const selected = workflowReadiness(item, contextPaths);
  if (selected.ready) return {kind:'ready', label:state.language === 'en' ? 'Ready now' : '可直接生成', detail:state.language === 'en' ? 'The selected analysis files satisfy all inputs.' : '当前分析范围已满足全部输入'};
  const projectedPaths = projectedDatasetPathsForFigure(item, contextPaths, contextPaths);
  const projected = workflowReadiness(item, projectedPaths);
  if (projected.ready) return {kind:'available', label:state.language === 'en' ? 'Can generate' : '可生成', detail:state.language === 'en' ? 'Click to match the required inputs from your selection.' : '点击后将从当前选择中匹配该图所需文件'};
  return {kind:'missing', label:state.language === 'en' ? 'Missing data' : '缺少数据', detail:projected.missing || selected.missing};
}

function setDatasetPathSelected(path, checked) {
  const selected = new Set(contextSelectedDatasetPaths().map(datasetPathKey));
  const key = datasetPathKey(path);
  if (checked) selected.add(key); else selected.delete(key);
  commitContextFileSelection(selected);
}

function commitContextFileSelection(selection) {
  const files = contextUsableFiles();
  const previous = contextSelectedDatasetPaths();
  const previousKeys = new Set(previous.map(datasetPathKey));
  const next = files.filter(file => contextFileIsSelectable(file) && selection.has(datasetPathKey(file.path))).map(file => file.path);
  const nextKeys = new Set(next.map(datasetPathKey));
  const byKey = new Map(files.map(file => [datasetPathKey(file.path), file]));
  const describe = path => {
    const file = byKey.get(datasetPathKey(path));
    return file ? {name:file.name, role:file.role, sample:file.sample || file.auto_sample || null} : {name:path.split(/[\\/]/).pop(), role:null, sample:null};
  };
  const added = next.filter(path => !previousKeys.has(datasetPathKey(path))).map(describe);
  const removed = previous.filter(path => !nextKeys.has(datasetPathKey(path))).map(describe);
  state.contextSelectedPaths = next;
  if (added.length || removed.length) {
    state.pendingPairing = null;
    const matches = state.figureTypes.filter(item => item.input_contract?.pairing?.requires_confirmation
      && workflowReadiness(item, next).ready && next.every(path => workflowRelevantRoles(item).has(byKey.get(datasetPathKey(path)).role)));
    if (matches.length === 1 && !confirmedBindings(matches[0], next).length) offerPairing(matches[0], next, false);
    state.recentWorkspaceOperation = {
      action:'analysis_file_selection_changed', added, removed,
      selected_count:next.length,
      selected_files:next.slice(0, 80).map(describe),
    };
    const format = items => items.map(item => item.sample ? `${item.name}（${item.sample}）` : item.name).join('、');
    const changes = [];
    if (added.length) changes.push(`新增：${format(added)}`);
    if (removed.length) changes.push(`移除：${format(removed)}`);
    const message = state.language === 'en'
      ? `Analysis files changed. ${added.length ? `Added: ${added.map(item => item.name).join(', ')}. ` : ''}${removed.length ? `Removed: ${removed.map(item => item.name).join(', ')}. ` : ''}${next.length} files are selected. The next request will use this selection.`
      : `分析文件已更新：${changes.join('；')}。当前选中 ${next.length} 个文件；接下来的对话和绘图会按这份选择重新检查。`;
    addMessage('system', message, 'ui:file-selection');
  }
  if (state.datasetScan && currentFigureTypeItem()) applyContextSelectionToFigure(currentFigureTypeItem());
  renderWorkspaceContext();
}

function contextUsableFiles() {
  return (state.datasetScan?.scan?.files || []).filter(file => file.usable);
}

function contextFileGroups(files=contextUsableFiles()) {
  const groups = new Map();
  for (const file of files) {
    const key = file.dataset_source_key || 'dataset';
    const source = state.datasetSources.find(item => item.key === key);
    if (!groups.has(key)) groups.set(key, {
      key,
      label:file.dataset_source_label || (state.language === 'en' ? 'Data source' : '数据源'),
      root:source?.scan?.root || source?.path || file.path?.replace(/[\\/][^\\/]+$/, '') || '',
      files:[],
    });
    groups.get(key).files.push(file);
  }
  return [...groups.values()];
}

function contextPickerPath(value) {
  return String(value || '').replaceAll('\\', '/').replace(/\/+$/, '');
}

function contextPickerRelativePath(file, group) {
  const full = contextPickerPath(file?.path);
  const root = contextPickerPath(group?.root);
  if (root && full.toLowerCase().startsWith(`${root.toLowerCase()}/`)) return full.slice(root.length + 1);
  return file?.name || full.split('/').pop() || full;
}

function contextPickerCurrentDirectory(group) {
  const key = group?.key || 'dataset';
  let current = contextPickerPath(state.contextPickerDirectories?.[key] || '').replace(/^\/+/, '');
  const paths = (group?.files || []).map(file => contextPickerRelativePath(file, group));
  if (current && !paths.some(path => path === current || path.startsWith(`${current}/`))) current = '';
  state.contextPickerDirectories[key] = current;
  return current;
}

function setContextPickerDirectory(group, directory) {
  if (!group) return;
  state.contextPickerDirectories[group.key] = contextPickerPath(directory).replace(/^\/+/, '');
  if ($('contextPickerSearch')) $('contextPickerSearch').value = '';
  renderContextFilePicker();
}

function contextFileIsCompatible(file) {
  return Boolean(file && file.role !== 'unknown' && fileSupportsRole(file, file.role));
}

function contextFileIsSelectable(file) {
  return contextFileIsCompatible(file);
}

function renderContextFileBrowser() {
  const target = $('contextFileBrowser');
  const counter = $('contextFileCount');
  if (!target || !counter) return;
  target.replaceChildren();
  const files = contextUsableFiles();
  const selectedKeys = new Set(contextSelectedDatasetPaths().map(datasetPathKey));
  const selectedFiles = files.filter(file => selectedKeys.has(datasetPathKey(file.path)));
  counter.textContent = state.language === 'en' ? `${selectedFiles.length} selected` : `已选 ${selectedFiles.length}`;
  if (!files.length) {
    const empty = document.createElement('div'); empty.className = 'context-empty context-selected-empty';
    empty.textContent = state.language === 'en' ? 'Import data before choosing analysis files.' : '请先导入数据，再选择参与分析的文件。';
    target.appendChild(empty);
    return;
  }
  if (!selectedFiles.length) {
    const empty = document.createElement('div'); empty.className = 'context-empty context-selected-empty';
    const title = document.createElement('strong'); title.textContent = state.language === 'en' ? 'No files in the analysis scope' : '尚未选择分析文件';
    const hint = document.createElement('span'); hint.textContent = state.language === 'en' ? 'Open the file picker to define the analysis scope.' : '点击“选择文件”，添加后即可查看能生成哪些图。';
    empty.append(title, hint); target.appendChild(empty);
    return;
  }
  const metrics = document.createElement('div'); metrics.className = 'context-selection-metrics';
  const roleGroups = [
    {label:'Hi-C', roles:['hic']},
    {label:state.language === 'en' ? 'Signals' : '信号', roles:['signal']},
    {label:state.language === 'en' ? 'Annotations' : '注释', roles:['gene_annotation','intervals']},
    {label:state.language === 'en' ? 'Results' : '结果', roles:['loops','insulation','boundaries','compartment','oe']},
  ];
  for (const group of roleGroups) {
    const count = selectedFiles.filter(file => group.roles.includes(file.role)).length;
    if (!count) continue;
    const metric = document.createElement('span'); metric.className = 'context-selection-metric';
    const number = document.createElement('strong'); number.textContent = String(count);
    const label = document.createElement('span'); label.textContent = group.label;
    metric.append(number, label); metrics.appendChild(metric);
  }
  if (metrics.childElementCount) target.appendChild(metrics);
  const list = document.createElement('div'); list.className = 'context-selected-list';
  const visibleFiles = state.contextShowAllSelected ? selectedFiles : selectedFiles.slice(0, 2);
  for (const file of visibleFiles) {
    const row = document.createElement('div'); row.className = 'context-selected-file'; row.title = file.path;
    const copy = document.createElement('div'); copy.className = 'context-selected-file-copy';
    const name = document.createElement('strong'); name.textContent = file.name;
    const meta = document.createElement('small'); meta.textContent = `${datasetRoleLabel(file.role)} · ${file.sample || file.auto_sample || (state.language === 'en' ? 'No sample name' : '未命名样本')}`;
    copy.append(name, meta);
    const remove = document.createElement('button'); remove.type = 'button'; remove.textContent = state.language === 'en' ? 'Remove' : '移除';
    remove.setAttribute('aria-label', `${state.language === 'en' ? 'Remove' : '移除'} ${file.name}`);
    remove.addEventListener('click', () => setDatasetPathSelected(file.path, false));
    row.append(copy, remove); list.appendChild(row);
  }
  target.appendChild(list);
  if (selectedFiles.length > 2) {
    const toggle = document.createElement('button'); toggle.type = 'button'; toggle.className = 'context-selected-toggle';
    toggle.textContent = state.contextShowAllSelected
      ? (state.language === 'en' ? 'Show fewer files' : '收起文件列表')
      : (state.language === 'en' ? `Show all ${selectedFiles.length} files` : `查看全部 ${selectedFiles.length} 个文件`);
    toggle.setAttribute('aria-expanded', String(state.contextShowAllSelected));
    toggle.addEventListener('click', () => { state.contextShowAllSelected = !state.contextShowAllSelected; renderContextFileBrowser(); });
    target.appendChild(toggle);
  }
}

function contextPickerRoleDefinitions(files) {
  const resultRoles = new Set(['intervals','loops','compartment','insulation','boundaries','oe']);
  return [
    {id:'compatible', label:state.language === 'en' ? 'Available for analysis' : '可用于分析', matches:file => contextFileIsCompatible(file)},
    {id:'all', label:state.language === 'en' ? 'All files' : '全部文件', matches:()=>true},
    {id:'hic', label:'Hi-C', matches:file => file.role === 'hic'},
    {id:'signal', label:state.language === 'en' ? 'Signal tracks' : '信号轨道', matches:file => file.role === 'signal'},
    {id:'results', label:state.language === 'en' ? 'Analysis results' : '分析结果', matches:file => resultRoles.has(file.role)},
    {id:'gene_annotation', label:state.language === 'en' ? 'Gene annotation' : '基因注释', matches:file => file.role === 'gene_annotation'},
    {id:'unknown', label:state.language === 'en' ? 'Unrecognized' : '未识别', matches:file => file.role === 'unknown'},
  ].map(entry => ({...entry, count:files.filter(entry.matches).length}));
}

function contextPickerFileStatus(file) {
  if (file.role === 'unknown') return state.language === 'en' ? 'Unrecognized' : '未识别';
  if (!contextFileIsCompatible(file)) return state.language === 'en' ? 'Unsupported' : '不支持';
  return state.language === 'en' ? 'Available' : '可选择';
}

function updateContextPickerCounts(visibleCount=null) {
  const selected = state.contextDraftSelection?.size || 0;
  if ($('contextPickerSelectionCount')) $('contextPickerSelectionCount').textContent = state.language === 'en' ? `${selected} files selected` : `已选择 ${selected} 个文件`;
  if (visibleCount != null && $('contextPickerVisibleCount')) $('contextPickerVisibleCount').textContent = state.language === 'en' ? `${visibleCount} items shown` : `当前显示 ${visibleCount} 个项目`;
}

function syncContextPickerRows() {
  document.querySelectorAll('#contextPickerList input[data-dataset-path]').forEach(input => {
    input.checked = Boolean(state.contextDraftSelection?.has(datasetPathKey(input.dataset.datasetPath)));
    input.closest('.context-picker-row')?.classList.toggle('selected', input.checked);
  });
}

function renderContextFilePicker() {
  const files = contextUsableFiles();
  const groups = contextFileGroups(files);
  const sourceTabs = $('contextPickerSourceTabs');
  const breadcrumb = $('contextPickerBreadcrumb');
  const navigation = $('contextPickerRoles');
  const list = $('contextPickerList');
  if (!sourceTabs || !breadcrumb || !navigation || !list) return;
  sourceTabs.replaceChildren(); breadcrumb.replaceChildren(); navigation.replaceChildren(); list.replaceChildren();
  if (!groups.length) {
    const empty = document.createElement('div'); empty.className = 'context-picker-empty'; empty.textContent = state.language === 'en' ? 'No imported files.' : '当前没有已导入文件。'; list.appendChild(empty); updateContextPickerCounts(0); return;
  }
  if (!groups.some(group => group.key === state.contextPickerSourceKey)) state.contextPickerSourceKey = groups[0].key;
  const active = groups.find(group => group.key === state.contextPickerSourceKey) || groups[0];
  for (const group of groups) {
    const button = document.createElement('button'); button.type = 'button'; button.className = group.key === active.key ? 'active' : '';
    button.textContent = `${group.label} (${group.files.length})`;
    button.addEventListener('click', () => { state.contextPickerSourceKey = group.key; state.contextPickerRole = 'compatible'; renderContextFilePicker(); });
    sourceTabs.appendChild(button);
  }
  const currentDirectory = contextPickerCurrentDirectory(active);
  const rootCrumb = document.createElement('span'); rootCrumb.textContent = state.language === 'en' ? 'Workspace' : '工作区'; breadcrumb.appendChild(rootCrumb);
  const crumbParts = [active.label, ...currentDirectory.split('/').filter(Boolean)];
  for (const [index, part] of crumbParts.entries()) {
    const separator = document.createElement('i'); separator.textContent = '›'; breadcrumb.appendChild(separator);
    const button = document.createElement('button'); button.type = 'button'; button.textContent = part;
    const targetDirectory = index === 0 ? '' : crumbParts.slice(1, index + 1).join('/');
    button.className = index === crumbParts.length - 1 ? 'current' : '';
    button.addEventListener('click', () => setContextPickerDirectory(active, targetDirectory));
    breadcrumb.appendChild(button);
  }
  const definitions = contextPickerRoleDefinitions(active.files);
  if (!definitions.some(entry => entry.id === state.contextPickerRole && entry.count)) state.contextPickerRole = definitions.find(entry => entry.count)?.id || 'all';
  const activeDefinition = definitions.find(entry => entry.id === state.contextPickerRole) || definitions[0];
  const navTitle = document.createElement('strong'); navTitle.textContent = state.language === 'en' ? 'Quick access' : '快速访问'; navigation.appendChild(navTitle);
  for (const entry of definitions) {
    if (!entry.count && !['all','unknown'].includes(entry.id)) continue;
    const button = document.createElement('button'); button.type = 'button'; button.className = entry.id === state.contextPickerRole ? 'active' : '';
    const label = document.createElement('span'); label.textContent = entry.label;
    const count = document.createElement('em'); count.textContent = String(entry.count);
    button.append(label, count);
    button.addEventListener('click', () => { state.contextPickerRole = entry.id; renderContextFilePicker(); });
    navigation.appendChild(button);
  }
  const query = String($('contextPickerSearch')?.value || '').trim().toLowerCase();
  const matching = active.files.filter(file => {
    const haystack = `${file.name} ${file.sample || file.auto_sample || ''} ${datasetRoleLabel(file.role)}`.toLowerCase();
    return activeDefinition.matches(file) && (!query || haystack.includes(query));
  });
  const visible = [];
  const folders = new Map();
  for (const file of matching) {
    const relativePath = contextPickerRelativePath(file, active);
    if (query) {
      visible.push(file);
      continue;
    }
    const prefix = currentDirectory ? `${currentDirectory}/` : '';
    if (prefix && !relativePath.startsWith(prefix)) continue;
    const remainder = prefix ? relativePath.slice(prefix.length) : relativePath;
    const parts = remainder.split('/').filter(Boolean);
    if (parts.length > 1) {
      const name = parts[0];
      const path = currentDirectory ? `${currentDirectory}/${name}` : name;
      if (!folders.has(path)) folders.set(path, {name, path, count:0});
      folders.get(path).count += 1;
    } else if (parts.length === 1) {
      visible.push(file);
    }
  }
  for (const folder of [...folders.values()].sort((left, right) => left.name.localeCompare(right.name))) {
    const row = document.createElement('button'); row.type = 'button'; row.className = 'context-picker-folder-row'; row.title = `${contextPickerPath(active.root)}/${folder.path}`;
    const primary = document.createElement('span'); primary.className = 'context-picker-folder-primary';
    const icon = document.createElement('span'); icon.className = 'context-picker-folder-icon'; icon.textContent = '▰';
    const name = document.createElement('strong'); name.textContent = folder.name; primary.append(icon, name);
    const type = document.createElement('span'); type.textContent = state.language === 'en' ? 'Folder' : '文件夹';
    const count = document.createElement('span'); count.textContent = state.language === 'en' ? `${folder.count} matching files` : `${folder.count} 个匹配文件`;
    const action = document.createElement('span'); action.className = 'available'; action.textContent = state.language === 'en' ? 'Open' : '打开';
    row.append(primary, type, count, action);
    row.addEventListener('click', () => setContextPickerDirectory(active, folder.path));
    list.appendChild(row);
  }
  if (!visible.length && !folders.size) {
    const empty = document.createElement('div'); empty.className = 'context-picker-empty'; empty.textContent = state.language === 'en' ? 'No matching files.' : '没有符合条件的文件。'; list.appendChild(empty);
  }
  for (const file of visible) {
    const selectable = contextFileIsSelectable(file);
    const row = document.createElement('label'); row.className = `context-picker-row${state.contextDraftSelection?.has(datasetPathKey(file.path)) ? ' selected' : ''}${selectable ? '' : ' disabled'}`; row.title = file.path;
    const primary = document.createElement('span'); primary.className = 'context-picker-primary';
    const checkbox = document.createElement('input'); checkbox.type = 'checkbox'; checkbox.dataset.datasetPath = file.path; checkbox.checked = Boolean(state.contextDraftSelection?.has(datasetPathKey(file.path))); checkbox.disabled = !selectable;
    const name = document.createElement('strong'); name.textContent = file.name; primary.append(checkbox, name);
    const type = document.createElement('span'); type.textContent = datasetRoleLabel(file.role);
    const sample = document.createElement('span'); sample.textContent = file.sample || file.auto_sample || '—';
    const status = document.createElement('span'); status.className = selectable ? 'available' : 'unavailable'; status.textContent = contextPickerFileStatus(file);
    checkbox.addEventListener('change', () => {
      const key = datasetPathKey(file.path);
      if (checkbox.checked) state.contextDraftSelection.add(key); else state.contextDraftSelection.delete(key);
      syncContextPickerRows();
      updateContextPickerCounts(visible.length + folders.size);
    });
    row.append(primary, type, sample, status); list.appendChild(row);
  }
  updateContextPickerCounts(visible.length + folders.size);
}

function openContextFilePicker() {
  if (!contextUsableFiles().length) { openDataManagementDialog(); return; }
  state.contextDraftSelection = new Set(contextSelectedDatasetPaths().map(datasetPathKey));
  state.contextPickerRole = 'compatible';
  $('contextPickerSearch').value = '';
  renderContextFilePicker();
  openDialog('contextFileDialog', 'contextPickerSearch');
}

function applyContextFileSelection() {
  const selected = state.contextDraftSelection || new Set();
  commitContextFileSelection(selected);
  closeDialog('contextFileDialog');
  state.contextDraftSelection = null;
}

function applyContextSelectionToFigure(item=currentFigureTypeItem()) {
  if (!item || !state.datasetScan) {
    enforceDatasetSelectionForFigure(null, false);
    return;
  }
  enforceDatasetSelectionForFigure(null, false);
  const contextPaths = contextSelectedDatasetPaths();
  const figurePaths = new Set(projectedDatasetPathsForFigure(item, contextPaths, contextPaths).map(datasetPathKey));
  for (const input of document.querySelectorAll('#datasetFiles input[data-dataset-path]')) {
    input.checked = !input.disabled && figurePaths.has(datasetPathKey(input.dataset.datasetPath));
  }
  enforceDatasetSelectionForFigure(null, false);
}

async function chooseContextFigure(item) {
  if (!item?.ready) return;
  const readiness = contextFigureAvailability(item);
  if (!['ready', 'available'].includes(readiness.kind)) {
    openContextFilePicker();
    return;
  }
  if (item.input_contract?.pairing?.requires_confirmation) {
    const paths = contextSelectedDatasetPaths();
    return startWorkflow(item, contextFigureLabel(item), projectedDatasetPathsForFigure(item, paths, paths));
  }
  if (item.selection_mode === 'conversation') {
    openDialog('figureTypeDialog');
    requestAnimationFrame(() => openWorkflowConfigurator(item, contextFigureLabel(item)));
    return;
  }
  const select = $('figureTypeSelect');
  if (![...select.options].some(option => option.value === item.id)) return;
  select.value = item.id;
  select.dispatchEvent(new Event('change', {bubbles:true}));
  const contextPaths = contextSelectedDatasetPaths();
  const workflowPaths = projectedDatasetPathsForFigure(item, contextPaths, contextPaths);
  await startWorkflow(item, contextFigureLabel(item), workflowPaths);
}

function renderContextFigureTree() {
  const target = $('contextFigureTree');
  const counter = $('contextReadyCount');
  if (!target || !counter) return;
  target.replaceChildren();
  if (!state.figureTypes.length) {
    const empty = document.createElement('div'); empty.className = 'context-empty'; empty.textContent = state.language === 'en' ? 'Loading visualizations…' : '正在读取图形目录……'; target.appendChild(empty); return;
  }
  const labels = contextCategoryLabels();
  const icons = {basic_hic:'▦', comparison:'⇄', compartment:'C', tad:'⌗', loop:'∞', pileup:'◉', tracks:'≋'};
  const order = ['basic_hic','comparison','compartment','tad','loop','tracks','pileup'];
  const entries = state.figureTypes.map(item => ({item, availability:contextFigureAvailability(item)}));
  const readyCount = entries.filter(entry => entry.availability.kind === 'ready').length;
  const availableCount = entries.filter(entry => entry.availability.kind === 'available').length;
  const generatableCount = readyCount + availableCount;
  counter.textContent = state.language === 'en' ? `${generatableCount} can generate` : `${generatableCount} 种可生成`;
  const selectedType = $('figureTypeSelect')?.value
    || (state.session?.spec?.metadata?.draft ? '' : state.session?.spec?.figure_type)
    || '';
  let openedGeneratableGroup = false;
  const addCategory = (category, categoryEntries, container, muted=false) => {
    const rank = {ready:0, available:1, missing:2, unavailable:3};
    if (!categoryEntries.length) return;
    categoryEntries.sort((left, right) => rank[left.availability.kind] - rank[right.availability.kind] || contextFigureLabel(left.item).localeCompare(contextFigureLabel(right.item)));
    const group = document.createElement('details'); group.className = 'context-figure-group';
    const categoryReady = categoryEntries.filter(entry => ['ready','available'].includes(entry.availability.kind)).length;
    group.classList.toggle('has-available', categoryReady > 0);
    const containsCurrent = categoryEntries.some(entry => entry.item.id === selectedType);
    group.open = containsCurrent || (!muted && !openedGeneratableGroup && categoryReady > 0);
    if (group.open && categoryReady > 0) openedGeneratableGroup = true;
    const summary = document.createElement('summary');
    const categoryIcon = document.createElement('span'); categoryIcon.className = 'context-figure-category-icon'; categoryIcon.textContent = icons[category] || '◇';
    const headingCopy = document.createElement('span'); headingCopy.className = 'context-figure-category-copy';
    const heading = document.createElement('strong'); heading.textContent = labels[category] || category;
    headingCopy.append(heading);
    const groupStatus = document.createElement('span');
    groupStatus.className = categoryReady ? 'category-ready-count' : 'category-missing-count';
    groupStatus.textContent = state.language === 'en' ? `${categoryReady}/${categoryEntries.length}` : `${categoryReady}/${categoryEntries.length}`;
    summary.append(categoryIcon, headingCopy, groupStatus); group.appendChild(summary);
    const list = document.createElement('div'); list.className = 'context-figure-items';
    for (const {item, availability} of categoryEntries) {
      const button = document.createElement('button'); button.type = 'button';
      button.className = `context-figure-item ${availability.kind}${item.id === selectedType ? ' current' : ''}`;
      button.disabled = availability.kind === 'unavailable';
      button.title = `${contextFigureDescription(item)}${availability.detail ? `\n${availability.detail}` : ''}`;
      const copy = document.createElement('span'); copy.className = 'context-figure-item-copy';
      const name = document.createElement('strong'); name.textContent = contextFigureLabel(item);
      const detail = document.createElement('small');
      detail.textContent = ['ready', 'available'].includes(availability.kind) ? '' : (availability.detail || figureRequirementText(item));
      if (!detail.textContent) detail.hidden = true;
      const status = document.createElement('span'); status.className = 'context-figure-state'; status.textContent = availability.label;
      copy.append(name, detail); button.append(copy, status);
      button.addEventListener('click', () => chooseContextFigure(item));
      list.appendChild(button);
    }
    group.appendChild(list); container.appendChild(group);
  };
  for (const category of order) {
    addCategory(category, entries.filter(entry => entry.item.category === category && ['ready','available'].includes(entry.availability.kind)), target);
  }
  const remaining = entries.filter(entry => !['ready','available'].includes(entry.availability.kind));
  if (remaining.length) {
    const more = document.createElement('details'); more.className = 'context-figure-more';
    more.open = remaining.some(entry => entry.item.id === selectedType);
    const summary = document.createElement('summary');
    summary.textContent = state.language === 'en'
      ? `More visualizations · ${remaining.length} need data`
      : `其他图形 · ${remaining.length} 种需补充数据`;
    more.appendChild(summary);
    for (const category of order) {
      addCategory(category, remaining.filter(entry => entry.item.category === category), more, true);
    }
    target.appendChild(more);
  }
}

function renderWorkspaceContext() {
  if (!$('contextPane')) return;
  renderContextFileBrowser();
  renderPairing();
  renderContextFigureTree();
  const summary = $('contextSelectionSummary');
  const detail = $('contextSelectionDetail');
  const files = state.datasetScan?.scan?.files || [];
  const chosen = new Set(contextSelectedDatasetPaths().map(datasetPathKey));
  const selected = files.filter(file => file.usable && chosen.has(datasetPathKey(file.path)));
  if (!files.length) {
    summary.textContent = state.language === 'en' ? 'No data imported' : '尚未导入数据';
    detail.textContent = state.language === 'en' ? 'Import files to begin.' : '点击“管理数据”开始。';
    return;
  }
  const usableCount = files.filter(file => file.usable).length;
  const available = state.figureTypes.map(contextFigureAvailability);
  const readyCount = available.filter(item => item.kind === 'ready').length;
  const availableCount = available.filter(item => item.kind === 'available').length;
  summary.textContent = state.language === 'en'
    ? `${selected.length} files in analysis scope`
    : `${selected.length} 个文件参与分析`;
  detail.textContent = state.language === 'en'
    ? `${usableCount} imported · ${readyCount} ready · ${availableCount} can auto-match`
    : `已导入 ${usableCount} 个 · ${readyCount} 种可直接生成 · ${availableCount} 种可自动匹配`;
}

function workspaceContextForChat() {
  const files = (state.datasetScan?.scan?.files || []).filter(file => file.usable);
  const selected = new Set(contextSelectedDatasetPaths().map(datasetPathKey));
  const current = new Set((state.session?.spec?.data_sources || []).map(source => datasetPathKey(source.path)));
  const visualizations = state.figureTypes.map(item => {
    const availability = contextFigureAvailability(item);
    return {id:item.id, label:contextFigureLabel(item), category:item.category, status:availability.kind, missing:availability.kind === 'missing' ? availability.detail : null};
  });
  return {
    displayed_preview:state.previewVersionId ? {session_id:state.previewSessionId, version_id:state.previewVersionId, spec_hash:state.previewSpecHash} : null,
    reference_build:selectedReferenceBuild(),
    requested_region:datasetRegionMode() === 'manual' ? $('datasetGene').value.trim() : null,
    selected_figure_type:$('figureTypeSelect')?.value || null,
    imported_sources:includedDatasetSources().map(source => ({label:datasetSourceLabel(source), file_count:(source.scan?.files || []).filter(file => file.usable).length})),
    files:files.slice(0, 160).map(file => ({
      name:file.name, role:file.role, type:file.type, sample:file.sample || file.auto_sample || null,
      selected:selected.has(datasetPathKey(file.path)), in_current_figure:current.has(datasetPathKey(file.path)),
      source:file.dataset_source_label || null, resolutions:Array.isArray(file.resolutions) ? file.resolutions.slice(0, 16) : [],
    })),
    visualizations,
    recent_operation:state.recentWorkspaceOperation,
  };
}

function datasetSelectionForChat() {
  if (!state.datasetScan) return null;
  const pending = pendingPairing();
  return {
    pairing:pending && pending.bindings.length ? {
      figure_type:pending.item.id, version_id:state.session.version_id, selected_paths:pending.paths, workflow_bindings:pending.bindings,
      gene:datasetQuery(), resolution:selectedResolutionValue(),
    } : null,
    dataset_path:state.datasetScan.path,
    source_paths:state.datasetScan.sourcePaths || [state.datasetScan.path],
    // Chat works from the persistent analysis scope in the right pane.  The
    // current figure may use only a projection of that scope (for example one
    // Hi-C matrix), so sending selectedDatasetPaths() here made follow-up
    // requests lose files that the user had deliberately kept available.
    selected_paths:contextSelectedDatasetPaths(),
    reference_build:selectedReferenceBuild(),
    file_overrides:fileOverridesPayload(),
  };
}
function updateDirectFigureReadiness() {
  const select = $('figureTypeSelect');
  if (!select) return;
  [...select.options].forEach(option => {
    const item = state.figureTypes.find(value => value.id === option.value);
    if (!item) return;
    const readiness = state.datasetScan ? workflowReadiness(item) : {ready:false, missing:''};
    const contextPaths = state.datasetScan ? contextSelectedDatasetPaths() : [];
    const projectedReadiness = state.datasetScan
      ? workflowReadiness(item, projectedDatasetPathsForFigure(item, contextPaths, contextPaths))
      : readiness;
    let availability = 'waiting';
    let availabilityLabel = t('figureWaitingData');
    let availabilityDetail = '';
    if (!item.ready) {
      availability = 'unavailable';
      availabilityLabel = t('figureUnavailable');
    } else if (state.datasetScan && readiness.ready) {
      availability = 'ready';
      availabilityLabel = t('figureReady');
    } else if (state.datasetScan && projectedReadiness.ready) {
      availability = 'ready';
      availabilityLabel = t('figureReady');
      availabilityDetail = t('figureAutoSelect');
    } else if (state.datasetScan) {
      availability = 'missing';
      availabilityLabel = t('figureNeedsData');
      availabilityDetail = t('figureMissingDetail', projectedReadiness.missing);
    }
    option.dataset.availability = availability;
    option.dataset.availabilityLabel = availabilityLabel;
    option.dataset.availabilityDetail = availabilityDetail;
    // Keep the option selectable even when its current inputs are incomplete.
    // The build button remains disabled and shows the missing requirement,
    // while this lets users switch to a two-sample figure type without losing
    // their checked files.
    option.disabled = !item.ready;
    if (availability === 'ready' && !availabilityDetail) {
      option.title = contextFigureDescription(item);
    } else if (availability === 'ready') {
      option.title = state.language === 'en'
        ? `${contextFigureDescription(item)} Requires ${figureRequirementText(item)}; matching imported files will be selected automatically.`
        : `${contextFigureDescription(item)} 需要：${figureRequirementText(item)}；选择后将自动补齐已导入的匹配文件。`;
    } else if (availability === 'missing') {
      option.title = `${contextFigureDescription(item)} ${state.language === 'en' ? `Missing: ${projectedReadiness.missing}` : `缺少：${projectedReadiness.missing}`}`;
    } else {
      option.title = `${contextFigureDescription(item)} ${availabilityLabel}`;
    }
  });
  select.title = select.selectedOptions[0]?.title || '';
  syncFigureTypeChoices();
}
function syncFigureTypeChoices() {
  const selected = $('figureTypeSelect')?.value || '';
  document.querySelectorAll('#figureTypeChoices [data-figure-type]').forEach(button => {
    const option = [...$('figureTypeSelect').options].find(item => item.value === button.dataset.figureType);
    const current = button.dataset.figureType === selected;
    const availability = option?.dataset.availability || 'waiting';
    const availabilityLabel = option?.dataset.availabilityLabel || t('figureWaitingData');
    const availabilityDetail = option?.dataset.availabilityDetail || '';
    button.classList.toggle('current', current);
    for (const kind of ['ready', 'missing', 'waiting', 'unavailable']) button.classList.toggle(`is-${kind}`, availability === kind);
    button.setAttribute('aria-pressed', String(current));
    button.disabled = Boolean(option?.disabled);
    button.title = option?.title || '';
    const status = button.querySelector('.figure-choice-state');
    const detail = button.querySelector('.figure-choice-detail');
    if (status) status.textContent = availabilityLabel;
    if (detail) {
      detail.textContent = availabilityDetail;
      detail.hidden = !availabilityDetail;
    }
    const name = button.querySelector('.figure-choice-name')?.textContent || '';
    button.setAttribute('aria-label', [name, availabilityLabel, availabilityDetail].filter(Boolean).join('。'));
  });
}
function renderFigureTypeChoices() {
  const select = $('figureTypeSelect');
  const target = $('figureTypeChoices');
  if (!select || !target) return;
  target.replaceChildren();
  for (const optionGroup of select.querySelectorAll('optgroup')) {
    const section = document.createElement('section');
    section.className = 'figure-choice-group';
    section.setAttribute('aria-label', optionGroup.label);
    const heading = document.createElement('strong');
    heading.className = 'figure-choice-group-label';
    heading.textContent = optionGroup.label;
    const options = document.createElement('div');
    options.className = 'figure-choice-options';
    for (const option of optionGroup.querySelectorAll('option')) {
      const button = document.createElement('button');
      button.type = 'button';
      button.dataset.figureType = option.value;
      const main = document.createElement('span');
      main.className = 'figure-choice-main';
      const name = document.createElement('strong');
      name.className = 'figure-choice-name';
      name.textContent = option.textContent;
      const status = document.createElement('span');
      status.className = 'figure-choice-state';
      const detail = document.createElement('small');
      detail.className = 'figure-choice-detail';
      detail.hidden = true;
      main.append(name, status);
      button.append(main, detail);
      button.addEventListener('click', () => {
        select.value = option.value;
        select.dispatchEvent(new Event('change', {bubbles:true}));
      });
      options.appendChild(button);
    }
    section.append(heading, options);
    target.appendChild(section);
  }
  syncFigureTypeChoices();
}
async function loadFigureTypes() {
  try {
    const catalog = await api(`/api/figure-types?language=${encodeURIComponent(state.language)}`);
    state.figureTypes = catalog.figure_types;
    const select = $('figureTypeSelect');
    // Conversation workflows (for example tracks_integrated) are rendered by
    // the workflow list below, not by this direct-figure selector.  Do not
    // leave the native select visually blank when such a workflow is current.
    const currentFigureType = state.session?.spec?.metadata?.draft ? '' : state.session?.spec?.figure_type;
    const selectable = new Set(state.figureTypes.filter(value => value.selection_mode === 'direct').map(value => value.id));
    const selectedValue = selectable.has(currentFigureType)
      ? currentFigureType
      : selectable.has(select.value) ? select.value : '';
    select.replaceChildren();
    const categories = ['basic_hic', 'comparison', 'compartment', 'tad', 'loop'];
    const categoryLabels = state.language === 'en'
      ? {basic_hic:'Basic Hi-C', comparison:'Sample comparison', compartment:'Compartment', tad:'TAD', loop:'Loop'}
      : {basic_hic:'基础 Hi-C', comparison:'样本对比', compartment:'Compartment', tad:'TAD', loop:'Loop'};
    const englishLabels = {hic_triangle:'Triangular Hi-C heatmap',hic_square:'Square Hi-C heatmap',hic_multi:'Two-sample square Hi-C comparison',hic_triangle_multi:'Two-sample triangular Hi-C comparison',compartment:'A/B compartment',tad_insulation:'TAD boundary region',loop_heatmap:'Loop heatmap',loop_integrated:'Integrated loop-annotated heatmap'};
    for (const category of categories) {
      const group = document.createElement('optgroup');
      group.label = categoryLabels[category];
      for (const item of state.figureTypes.filter(value => value.category === category && value.selection_mode === 'direct')) {
        const option = document.createElement('option');
        option.value = item.id;
        const label = state.language === 'en' ? (englishLabels[item.id] || item.label) : item.label;
        option.textContent = item.ready ? label : `${label}${t('extraInput')}`;
        option.disabled = !item.ready;
        option.title = item.ready ? contextFigureDescription(item) : `${contextFigureDescription(item)} ${state.language === 'en' ? 'Requires' : '需要：'} ${(item.requires || []).join(state.language === 'en' ? ', ' : '、')}`;
        group.appendChild(option);
      }
      if (group.children.length) select.appendChild(group);
    }
    select.value = selectable.has(selectedValue) ? selectedValue : '';
    renderFigureTypeChoices();
    closeWorkflowConfigurator();
    const workflowList = $('workflowCatalog'); workflowList.replaceChildren();
    const workflowEnglish = {
      compartment_multi:'Multi-sample compartment comparison', tad_multi:'Multi-sample TAD comparison',
      loop_multi:'Multi-sample loop comparison', loop_integrated_multi:'Multi-sample integrated loop comparison',
      tracks_integrated:'Integrated Hi-C multi-omics view', tracks_mixed:'Track-only view',
    };
    const workflowCategories = ['comparison','compartment','tad','loop','tracks'];
    const workflowCategoryLabels = state.language === 'en'
      ? {comparison:'Comparison',compartment:'Compartment',tad:'TAD',loop:'Loop',tracks:'Tracks'}
      : {comparison:'样本对比',compartment:'Compartment',tad:'TAD',loop:'Loop',tracks:'基因组轨道'};
    for (const category of workflowCategories) {
      const items = state.figureTypes.filter(value => value.selection_mode === 'conversation' && value.category === category);
      if (!items.length) continue;
      const group = document.createElement('section'); group.className = 'workflow-group';
      const heading = document.createElement('div'); heading.className = 'workflow-category';
      const categoryName = document.createElement('strong'); categoryName.textContent = workflowCategoryLabels[category];
      const categoryCount = document.createElement('span'); categoryCount.textContent = String(items.length);
      heading.append(categoryName, categoryCount);
      const groupItems = document.createElement('div'); groupItems.className = 'workflow-group-items';
      for (const item of items) {
        const row = document.createElement('button'); row.type = 'button'; row.className = 'workflow-item';
        row.workflowItem = item;
        const main = document.createElement('span'); main.className = 'workflow-item-main';
        const name = document.createElement('strong'); name.textContent = state.language === 'en' ? (workflowEnglish[item.id] || item.label) : item.label;
        const requirement = document.createElement('span'); requirement.className = 'workflow-item-requirement';
        requirement.textContent = `${t('workflowNeeds')}: ${(item.requires || []).join(state.language === 'en' ? ', ' : '、')}`;
        main.append(name, requirement);
        const action = document.createElement('em'); action.className = 'workflow-item-action'; action.textContent = t('useWorkflow');
        row.append(main, action);
        row.title = state.language === 'en' ? contextFigureDescription(item) : `${item.description}。点击后复用当前数据。`;
        row.addEventListener('click', () => openWorkflowConfigurator(item, workflowEnglish[item.id] || item.label));
        groupItems.appendChild(row);
      }
      group.append(heading, groupItems); workflowList.appendChild(group);
    }
    updateFigureTypeHint();
    enforceDatasetSelectionForFigure();
    updateWorkflowReadiness();
  } catch (_) { $('figureTypeHint').textContent = state.language === 'en' ? 'Could not load the figure type catalog.' : '无法读取图类型目录。'; }
}
function workflowRelevantRoles(item) {
  // The backend catalogue is the only source of truth.  In particular, do
  // not infer an Insulation input from the word "TAD": a boundary table and
  // a complete insulation grid are different scientific inputs even though
  // their filenames and columns may look similar.
  return new Set(item?.input_contract?.allowed_roles || []);
}

// A detected scientific role must also use the source format accepted by the
// official CFIZZ layer. In particular, ``intervals`` means a BED annotation;
// an insulation/boundary TSV is not a generic interval track. Keep this
// client-side check in sync with the server so incompatible rows never look
// selectable and the user gets feedback before pressing Build.
function fileSupportsRole(file, role=file?.role) {
  if (!file || !role) return false;
  const allowed = {
    hic: new Set(['cool', 'mcool']),
    signal: new Set(['bigwig']),
    gene_annotation: new Set(['gtf', 'gff']),
    intervals: new Set(['bed']),
    loops: new Set(['bedpe', 'loop_tsv', 'tsv']),
    compartment: new Set(['compartment_tsv', 'tsv']),
    insulation: new Set(['insulation_tsv', 'tsv']),
    boundaries: new Set(['tad_tsv', 'tsv']),
    oe: new Set(['oe_npy']),
  }[role];
  return !allowed || allowed.has(String(file.type || '').toLowerCase());
}

function compatibleRolesForFile(file) {
  return (file?.allowed_roles || (file?.role === 'unknown' ? [] : [file?.role]))
    .filter(role => fileSupportsRole(file, role));
}

function fileOverridesPayload() {
  return Object.fromEntries(Object.entries(state.fileOverrides || {}).filter(([, value]) => value && Object.keys(value).length));
}

function datasetFileByPath(path) {
  const key = datasetPathKey(path);
  return (state.datasetScan?.scan?.files || []).find(file => datasetPathKey(file.path) === key) || null;
}

function compactSample(value) {
  return String(value || '').toLowerCase().replace(/[^a-z0-9]+/g, '');
}

function suggestedCompanion(anchor, candidates, usedPaths=new Set()) {
  const anchorKey = compactSample(anchor.sample || anchor.auto_sample || anchor.name);
  const scored = candidates
    .filter(candidate => !usedPaths.has(datasetPathKey(candidate.path)))
    .map(candidate => {
      const candidateKey = compactSample(candidate.sample || candidate.auto_sample || candidate.name);
      const score = anchorKey && candidateKey === anchorKey ? 3
        : anchorKey && candidateKey.includes(anchorKey) ? 2
          : candidateKey && anchorKey.includes(candidateKey) ? 1 : 0;
      return {candidate, score};
    })
    .sort((a, b) => b.score - a.score || a.candidate.name.localeCompare(b.candidate.name));
  if (!scored.length || scored[0].score === 0) return null;
  if (scored.length > 1 && scored[0].score === scored[1].score) return null;
  return scored[0].candidate;
}

function closeWorkflowConfigurator() {
  const panel = $('workflowConfigurator');
  const catalog = panel?.closest('.workflow-catalog');
  if (!panel || !catalog) return;
  panel.hidden = true;
  panel.replaceChildren();
  catalog.classList.remove('configuring');
  state.activeWorkflow = null;
}

function openWorkflowConfigurator(item, displayLabel) {
  const panel = $('workflowConfigurator');
  const files = (state.datasetScan?.scan?.files || []).filter(file => file.usable && file.role !== 'unknown');
  if (!files.length) {
    switchSidebar('settings');
    $('workflowActionHint').textContent = t('loadFigureFirst');
    $('workflowActionHint').hidden = false;
    return;
  }
  const roles = workflowRelevantRoles(item);
  const candidates = files.filter(file => roles.has(file.role) && fileSupportsRole(file, file.role));
  const globallySelected = new Set(contextSelectedDatasetPaths().map(datasetPathKey));
  const contract = item.input_contract || {};
  const roleRules = contract.roles || {};
  const pairing = contract.pairing || null;
  state.activeWorkflow = {item, displayLabel};
  const catalog = panel.closest('.workflow-catalog');
  catalog.open = true;
  catalog.classList.add('configuring');
  panel.replaceChildren(); panel.hidden = false;
  const header = document.createElement('div'); header.className = 'workflow-config-header';
  const title = document.createElement('strong'); title.textContent = `${t('workflowInputs')}：${displayLabel}`;
  const controls = document.createElement('span');
  const back = document.createElement('button'); back.type = 'button'; back.className = 'workflow-config-back'; back.textContent = t('backToWorkflows');
  const recommended = document.createElement('button'); recommended.type = 'button'; recommended.textContent = t('selectRecommended');
  const all = document.createElement('button'); all.type = 'button'; all.textContent = t('selectAll');
  const clear = document.createElement('button'); clear.type = 'button'; clear.textContent = t('clearAll');
  controls.append(back, recommended, all, clear); header.append(title, controls); panel.appendChild(header);
  if (['loop_integrated','loop_integrated_multi','loop_multi'].includes(item.id)) {
    const omitted = files.filter(file => globallySelected.has(datasetPathKey(file.path))
      && ['gene_annotation','signal','intervals'].includes(file.role));
    if (omitted.length) {
      const notice = document.createElement('small');
      notice.className = 'loop-track-notice';
      notice.textContent = omittedTrackNotice(omitted.map(file => file.name));
      panel.append(notice);
    }
  }
  back.addEventListener('click', () => {
    closeWorkflowConfigurator();
    const body = catalog.closest('.figure-dialog-body');
    if (body) body.scrollTop = Math.max(0, catalog.offsetTop - 8);
  });
  const list = document.createElement('div'); list.className = 'workflow-input-list'; panel.appendChild(list);
  const status = document.createElement('small'); status.className = 'workflow-config-status'; panel.appendChild(status);
  const build = document.createElement('button'); build.type = 'button'; build.className = 'primary workflow-config-build'; panel.appendChild(build);

  if (pairing) {
    const anchorRole = pairing.anchor_role || 'hic';
    const companionRoles = pairing.companion_roles || [];
    const anchors = candidates.filter(file => file.role === anchorRole);
    const anchorRule = roleRules[anchorRole] || {min:1, max:null};
    const rows = [];
    for (const anchor of anchors) {
      const row = document.createElement('div'); row.className = 'workflow-pair-row'; row.dataset.anchorPath = anchor.path;
      const anchorLabel = document.createElement('label'); anchorLabel.className = 'workflow-pair-anchor';
      const checkbox = document.createElement('input'); checkbox.type = 'checkbox'; checkbox.dataset.workflowAnchor = anchor.path;
      const anchorName = document.createElement('span'); anchorName.textContent = anchor.name;
      anchorLabel.append(checkbox, anchorName); row.appendChild(anchorLabel);
      const sample = document.createElement('input'); sample.type = 'text'; sample.className = 'workflow-sample-name'; sample.value = anchor.sample || anchor.auto_sample || anchor.name.replace(/\.[^.]+$/, ''); sample.placeholder = t('sampleName'); sample.maxLength = 120; row.appendChild(sample);
      const selectors = {};
      for (const role of companionRoles) {
        const select = document.createElement('select'); select.className = 'workflow-companion-select'; select.dataset.companionRole = role;
        const empty = document.createElement('option'); empty.value = ''; empty.textContent = state.language === 'en' ? `Choose ${datasetRoleLabel(role)}` : `选择${datasetRoleLabel(role)}`; select.appendChild(empty);
        for (const file of candidates.filter(value => value.role === role)) {
          const option = document.createElement('option'); option.value = file.path; option.textContent = `${file.name}${file.sample ? ` · ${file.sample}` : ''}`; select.appendChild(option);
        }
        selectors[role] = select;
        row.appendChild(select);
      }
      rows.push({row, anchor, checkbox, sample, selectors});
      list.appendChild(row);
    }
    const confirmation = document.createElement('label'); confirmation.className = 'workflow-pair-confirm';
    const confirmInput = document.createElement('input'); confirmInput.type = 'checkbox';
    confirmation.append(confirmInput, document.createTextNode(t('confirmPairing'))); list.appendChild(confirmation);

    const selectSuggestions = () => {
      const used = new Set();
      for (const entry of rows.filter(value => value.checkbox.checked)) {
        for (const role of companionRoles) {
          const current = entry.selectors[role].value;
          if (current && !used.has(datasetPathKey(current))) {
            used.add(datasetPathKey(current));
            continue;
          }
          const available = candidates.filter(file => file.role === role);
          const checked = available.filter(file => globallySelected.has(datasetPathKey(file.path)));
          const suggestion = suggestedCompanion(entry.anchor, checked.length ? checked : available, used);
          entry.selectors[role].value = suggestion?.path || '';
          if (suggestion) used.add(datasetPathKey(suggestion.path));
        }
      }
    };
    const pairingData = () => {
      const selectedRows = rows.filter(entry => entry.checkbox.checked);
      const paths = candidates.filter(file => globallySelected.has(datasetPathKey(file.path))
        && file.role !== anchorRole && !companionRoles.includes(file.role)).map(file => file.path);
      const bindings = [];
      const usedCompanions = new Set();
      let complete = selectedRows.length >= Number(anchorRule.min || 0) && (anchorRule.max == null || selectedRows.length <= Number(anchorRule.max));
      let duplicate = false;
      for (const entry of selectedRows) {
        paths.push(entry.anchor.path);
        const companions = {};
        for (const role of companionRoles) {
          const companionPath = entry.selectors[role].value;
          if (!companionPath) complete = false;
          else {
            const key = datasetPathKey(companionPath);
            if (usedCompanions.has(key)) duplicate = true;
            usedCompanions.add(key);
            companions[role] = companionPath;
            paths.push(companionPath);
          }
        }
        if (!entry.sample.value.trim()) complete = false;
        bindings.push({sample:entry.sample.value.trim(), anchor_role:anchorRole, anchor_path:entry.anchor.path, companions});
      }
      return {paths:[...new Set(paths)], bindings, complete, duplicate};
    };
    const refresh = () => {
      const data = pairingData();
      const readiness = workflowReadiness(item, data.paths);
      const confirmed = !pairing.requires_confirmation || confirmInput.checked;
      const ready = readiness.ready && data.complete && !data.duplicate && confirmed;
      const problem = data.duplicate
        ? (state.language === 'en' ? 'A companion file cannot be assigned to two samples.' : '同一个配套文件不能分配给两个样本。')
        : !data.complete
          ? (state.language === 'en' ? 'Select every required companion and enter each sample name.' : '请为每个样本选择完整的配套文件并填写样本名。')
          : !confirmed
            ? t('confirmPairing')
            : readiness.missing;
      status.textContent = ready
        ? (state.language === 'en' ? `${data.bindings.length} sample pairings confirmed. Ready to build.` : `已确认 ${data.bindings.length} 组样本对应关系，可以生成。`)
        : (state.language === 'en' ? `Not ready: ${problem}` : `尚不能生成：${problem}`);
      status.classList.toggle('error', !ready);
      build.disabled = !ready;
      build.textContent = `${t('buildWorkflow')}「${displayLabel}」`;
    };
    const setAnchors = mode => {
      const maximum = anchorRule.max == null ? Number.POSITIVE_INFINITY : Number(anchorRule.max);
      const minimum = Number(anchorRule.min || 0);
      let selectedCount = 0;
      for (const entry of rows) {
        const preferred = globallySelected.has(datasetPathKey(entry.anchor.path));
        entry.checkbox.checked = mode === 'all' || mode === 'recommended' && preferred;
        if (entry.checkbox.checked && selectedCount >= maximum) entry.checkbox.checked = false;
        if (entry.checkbox.checked) selectedCount += 1;
      }
      if (mode === 'recommended' && selectedCount < minimum) {
        for (const entry of rows) {
          if (selectedCount >= minimum || selectedCount >= maximum) break;
          if (!entry.checkbox.checked) { entry.checkbox.checked = true; selectedCount += 1; }
        }
      }
      if (mode === 'clear') rows.forEach(entry => { entry.checkbox.checked = false; });
      confirmInput.checked = false;
      selectSuggestions();
      refresh();
    };
    recommended.addEventListener('click', () => setAnchors('recommended'));
    all.addEventListener('click', () => setAnchors('all'));
    clear.addEventListener('click', () => setAnchors('clear'));
    list.addEventListener('change', event => {
      if (event.target !== confirmInput) confirmInput.checked = false;
      if (event.target.matches('input[data-workflow-anchor]')) selectSuggestions();
      refresh();
    });
    list.addEventListener('input', event => {
      if (event.target.matches('.workflow-sample-name')) {
        confirmInput.checked = false;
        const file = datasetFileByPath(event.target.closest('.workflow-pair-row')?.dataset.anchorPath);
        if (file) {
          file.sample = event.target.value.trim() || file.auto_sample || null;
          state.fileOverrides[file.path] = {...(state.fileOverrides[file.path] || {}), sample:file.sample || ''};
        }
        refresh();
      }
    });
    build.addEventListener('click', () => {
      const data = pairingData();
      startWorkflow(item, displayLabel, data.paths, data.bindings, confirmInput.checked);
    });
    setAnchors('recommended');
  } else {
    for (const file of candidates) {
      const label = document.createElement('label'); label.className = 'workflow-input-file'; label.title = file.path;
      const input = document.createElement('input'); input.type = 'checkbox'; input.dataset.workflowPath = file.path;
      const name = document.createElement('span'); name.textContent = file.name;
      const meta = document.createElement('small'); meta.textContent = `${datasetRoleLabel(file.role)}${file.sample ? ` · ${file.sample}` : ''}`;
      label.append(input, name, meta); list.appendChild(label);
    }
    const workflowPaths = () => [...list.querySelectorAll('input[data-workflow-path]:checked')].map(input => input.dataset.workflowPath);
    const refresh = () => {
      const readiness = workflowReadiness(item, workflowPaths());
      status.textContent = readiness.ready
        ? (state.language === 'en' ? `${workflowPaths().length} compatible files selected. Ready to build.` : `已选择 ${workflowPaths().length} 个兼容文件，可以生成。`)
        : (state.language === 'en' ? `Missing: ${readiness.missing}` : `还缺少：${readiness.missing}`);
      status.classList.toggle('error', !readiness.ready);
      build.disabled = !readiness.ready;
      build.textContent = `${t('buildWorkflow')}「${displayLabel}」`;
    };
    const setChecks = mode => {
      const selectedPerRole = {};
      list.querySelectorAll('input[data-workflow-path]').forEach(input => {
        const file = datasetFileByPath(input.dataset.workflowPath);
        const rule = roleRules[file?.role] || {min:0, max:null};
        let checked = mode === 'all' || mode === 'recommended' && globallySelected.has(datasetPathKey(file?.path));
        const roleCount = selectedPerRole[file?.role] || 0;
        if (checked && rule.max != null && roleCount >= Number(rule.max)) checked = false;
        input.checked = checked;
        if (checked) selectedPerRole[file.role] = roleCount + 1;
      });
      if (mode === 'recommended') {
        for (const [role, rule] of Object.entries(roleRules)) {
          let count = list.querySelectorAll(`input[data-workflow-path]:checked`).length
            ? workflowPaths().map(datasetFileByPath).filter(file => file?.role === role).length : 0;
          for (const input of list.querySelectorAll('input[data-workflow-path]')) {
            const file = datasetFileByPath(input.dataset.workflowPath);
            if (file?.role !== role || input.checked || count >= Number(rule.min || 0)) continue;
            input.checked = true; count += 1;
          }
        }
      }
      refresh();
    };
    recommended.addEventListener('click', () => setChecks('recommended'));
    all.addEventListener('click', () => setChecks('all'));
    clear.addEventListener('click', () => setChecks('clear'));
    list.addEventListener('change', refresh);
    build.addEventListener('click', () => startWorkflow(item, displayLabel, workflowPaths()));
    setChecks('recommended');
  }
  requestAnimationFrame(() => {
    const body = catalog.closest('.figure-dialog-body');
    if (body) body.scrollTop = Math.max(0, catalog.offsetTop - 8);
  });
}
// Only the files shown in the pairing panel may be confirmed by a chat reply.
// Changing the analysis scope, sample labels or reference invalidates the offer.
function pairingScope() {
  return JSON.stringify([contextSelectedDatasetPaths().sort(), fileOverridesPayload(), selectedReferenceBuild()]);
}

function pendingPairing() {
  const pending = state.pendingPairing;
  if (pending && pending.scope !== pairingScope()) state.pendingPairing = null;
  return state.pendingPairing;
}

function confirmedBindings(item, paths) {
  const spec = state.session?.spec;
  if (!item?.input_contract?.pairing || item.id !== spec?.figure_type) return [];
  const bindings = spec.metadata?.workflow_bindings || [];
  const roles = [item.input_contract.pairing.anchor_role, ...item.input_contract.pairing.companion_roles];
  const paired = bindings.flatMap(row => [row.anchor_path, ...Object.values(row.companions)]);
  const files = paths.map(datasetFileByPath).filter(file => file && roles.includes(file.role));
  if (!paired.length || paired.length !== files.length || !files.every(file => paired.includes(file.path))) return [];
  for (const binding of bindings) {
    for (const path of [binding.anchor_path, ...Object.values(binding.companions)]) {
      const override = state.fileOverrides[path]?.sample;
      if (override && override !== binding.sample) return [];
    }
  }
  return bindings;
}

function offerPairing(item, paths, focus=true) {
  const pairing = item.input_contract.pairing;
  const roles = [pairing.anchor_role, ...pairing.companion_roles];
  const files = paths.map(datasetFileByPath).filter(Boolean);
  const anchors = files.filter(file => file.role === pairing.anchor_role);
  const selected = contextSelectedDatasetPaths().map(datasetFileByPath).filter(file => file && roles.includes(file.role));
  const bindings = [];
  const used = new Set();
  // Never truncate a larger selection to the first sample or choose between tied files.
  let complete = anchors.length > 0 && selected.every(file => paths.includes(file.path));
  for (const anchor of anchors) {
    const companions = {};
    for (const role of pairing.companion_roles) {
      const candidate = suggestedCompanion(anchor, files.filter(file => file.role === role));
      if (!candidate || used.has(candidate.path)) { complete = false; break; }
      used.add(candidate.path);
      companions[role] = candidate.path;
    }
    bindings.push({sample:anchor.sample || anchor.auto_sample || anchor.name.replace(/\.[^.]+$/, ''),
      anchor_role:pairing.anchor_role, anchor_path:anchor.path, companions});
  }
  state.pendingPairing = {item, paths, bindings:complete ? bindings : [], scope:pairingScope()};
  renderPairing();
  if (focus) {
    closeDialog('figureTypeDialog');
    closeDialog('dataDialog');
    $('pairingPanel').scrollIntoView({block:'nearest'});
    (complete ? $('confirmPairing') : $('editPairing')).focus({preventScroll:true});
  }
}

function renderPairing() {
  const pending = pendingPairing();
  const panel = $('pairingPanel');
  panel.hidden = !pending;
  if (!pending) return;
  const en = state.language === 'en';
  const {item, bindings} = pending;
  $('pairingTitle').textContent = contextFigureLabel(item);
  $('pairingList').replaceChildren(...bindings.map(row => {
    const line = document.createElement('li');
    line.textContent = [row.anchor_path, ...Object.values(row.companions)]
      .map(path => datasetFileByPath(path).name).join(' → ');
    return line;
  }));
  $('pairingHint').textContent = bindings.length
    ? (en ? 'Check these files, then click below or reply “confirm pairing”.' : '请核对文件。也可以在聊天中回复“确认配对”。')
    : (en ? 'Select the exact file for each sample.' : '无法唯一匹配，请手动选择各样本对应的文件。');
  $('confirmPairing').textContent = en ? 'Confirm and plot' : '确认配对并生成';
  $('confirmPairing').hidden = !bindings.length;
  $('confirmPairing').disabled = state.datasetActionInFlight || Boolean(state.activeJob);
  $('editPairing').textContent = en ? 'Edit pairings' : '调整配对';
}

$('confirmPairing').addEventListener('click', () => {
  const pending = pendingPairing();
  if (!pending?.bindings.length) return renderPairing();
  const {item, paths, bindings} = pending;
  return startWorkflow(item, contextFigureLabel(item), paths, bindings, true);
});

$('editPairing').addEventListener('click', () => {
  const item = pendingPairing()?.item;
  if (!item) return renderPairing();
  openDialog('figureTypeDialog');
  openWorkflowConfigurator(item, contextFigureLabel(item));
});

function workflowPreparationDetail(paths) {
  const files = state.datasetScan?.scan?.files;
  if (!files?.length || !paths?.length) return t('preparing');
  const selected = new Set(paths.map(datasetPathKey));
  const inputs = files.filter(file => selected.has(datasetPathKey(file.path)));
  const hic = inputs.filter(file => file.role === 'hic').length;
  if (!inputs.length) return t('preparing');
  return state.language === 'en'
    ? `Checking ${inputs.length} of ${files.length} files (${hic} Hi-C) and preparing the figure settings…`
    : `正在核对 ${files.length} 个文件中选中的 ${inputs.length} 个文件（含 ${hic} 个 Hi-C），并准备绘图参数…`;
}

async function startWorkflow(item, displayLabel, workflowPaths=selectedDatasetPaths(), workflowBindings=[], pairingsConfirmed=false) {
  if (!Array.isArray(workflowPaths) || workflowPaths.length === 0) {
    openContextFilePicker();
    return;
  }
  const hint = $('workflowActionHint');
  if (!requireValidDatasetRegion()) {
    hint.textContent = datasetRegionError();
    hint.hidden = false;
    return;
  }
  const readiness = workflowReadiness(item, workflowPaths);
  if (!readiness.ready) {
    const message = state.language === 'en' ? `This workflow is not ready. Missing: ${readiness.missing}.` : `这个工作流还不能生成，缺少：${readiness.missing}。`;
    hint.textContent = message;
    hint.hidden = false;
    setStatus(state.language === 'en' ? 'Workflow needs more data' : '工作流需要补充数据', 'failed');
    addMessage('assistant', message, 'ui:workflow');
    return;
  }
  if (item.input_contract?.pairing?.requires_confirmation && !pairingsConfirmed) {
    workflowBindings = confirmedBindings(item, workflowPaths);
    if (!workflowBindings.length) return offerPairing(item, workflowPaths);
    pairingsConfirmed = true;
  }
  const selectedHicCount = state.datasetScan?.scan?.files
    ? state.datasetScan.scan.files.filter(file => file.usable && file.role === 'hic' && workflowPaths.map(datasetPathKey).includes(datasetPathKey(file.path))).length
    : (state.session?.spec?.data_sources || []).filter(source => ['cool', 'mcool'].includes(source.type)).length;
  if (item.id === 'hic_multi' && selectedHicCount < 2) {
    const message = state.language === 'en'
      ? 'Multi-sample Hi-C comparison needs at least two checked .cool/.mcool files.'
      : '多样本 Hi-C 对比至少需要勾选两个 .cool/.mcool 文件。';
    hint.textContent = message;
    hint.hidden = false;
    setStatus(state.language === 'en' ? 'Workflow needs more data' : '工作流需要补充数据', 'failed');
    addMessage('assistant', message, 'ui:workflow');
    return;
  }
  if ((!state.sessionId || isDraftSession()) && state.datasetScan) {
    if (!beginDatasetAction()) return;
    try {
      hint.hidden = true;
      setStatus(t('workflowBuilding'), 'running', workflowPreparationDetail(workflowPaths));
      const sessionId = `workflow_${Date.now()}`;
      const payload = await api('/api/sessions/from-dataset', {
        method:'POST',
        body:JSON.stringify({session_id:sessionId, path:state.datasetScan.path, source_paths:state.datasetScan.sourcePaths || [state.datasetScan.path], gene:datasetQuery(), reference_build:selectedReferenceBuild(), selected_paths:workflowPaths, figure_type:item.id, window:500000, resolution:selectedResolutionValue(), file_overrides:fileOverridesPayload(), workflow_bindings:workflowBindings, pairings_confirmed:pairingsConfirmed, render:true})
      });
      state.sessionId = payload.session_id;
      updateSession(payload);
      $('chatInput').disabled = false;
      $('chatForm').querySelector('button').disabled = false;
      const sourceNames = (payload.spec?.data_sources || [])
        .map(source => source.label || source.path?.split(/[\\/]/).pop())
        .filter(Boolean);
      const sourceSummary = sourceNames.length ? sourceNames.join(state.language === 'en' ? ', ' : '、') : (state.language === 'en' ? 'the selected compatible inputs' : '已选兼容数据');
      addMessage('assistant', `${t('workflowCreated')} ${displayLabel}${state.language === 'en' ? '. ' : '。'}${state.language === 'en' ? `Using: ${sourceSummary}.` : `使用数据：${sourceSummary}。`}`, 'data:workflow');
      watchJob(payload.job);
    } catch (error) {
      hint.textContent = error.message;
      hint.hidden = false;
      const missingInputs = error.status === 422;
      setStatus(
        missingInputs
          ? (state.language === 'en' ? 'Workflow needs more data' : '工作流需要补充数据')
          : (state.language === 'en' ? 'Workflow failed' : '工作流执行失败'),
        'failed',
      );
      addMessage('assistant', error.message, 'ui:workflow');
    } finally {
      finishDatasetAction();
    }
    return;
  }
  if (!state.sessionId) {
    switchSidebar('settings');
    $('workflowCatalog').closest('details').open = true;
    hint.textContent = t('loadFigureFirst');
    hint.hidden = false;
    const target = $('dataPath');
    target.focus();
    target.scrollIntoView({behavior:'smooth', block:'center'});
    return;
  }
  if (!beginDatasetAction()) return;
  try {
    setStatus(state.language === 'en' ? 'Starting workflow' : '正在启动工作流', 'running', workflowPreparationDetail(workflowPaths));
    const payload = await api(`/api/sessions/${state.sessionId}/workflow`, {
      method:'POST',
      body:JSON.stringify({
        figure_type:item.id,
        source_ids:selectedSourceIdsForSession(workflowPaths),
        dataset_path:state.datasetScan?.path || null,
        source_paths:state.datasetScan?.sourcePaths || [],
        selected_paths:workflowPaths,
        gene:datasetQuery(),
        reference_build:selectedReferenceBuild(),
        resolution:selectedResolutionValue(),
        file_overrides:fileOverridesPayload(),
        workflow_bindings:workflowBindings,
        pairings_confirmed:pairingsConfirmed,
        options:{},
        render:true,
      })
    });
    const sourceNames = (payload.spec?.data_sources || []).map(source => source.label || source.path?.split(/[\\/]/).pop()).filter(Boolean);
    const sourceSummary = sourceNames.length ? sourceNames.join(state.language === 'en' ? ', ' : '、') : (state.language === 'en' ? 'the current compatible inputs' : '当前兼容数据');
    addMessage('assistant', `${state.language === 'en' ? 'Started' : '已启动'} ${displayLabel}${state.language === 'en' ? '. ' : '。'}${state.language === 'en' ? `Using: ${sourceSummary}.` : `使用数据：${sourceSummary}。`}`, 'ui:workflow');
    updateSession(payload);
    watchJob(payload.job);
  } catch (error) {
    const missingInputs = error.status === 422;
    setStatus(
      missingInputs
        ? (state.language === 'en' ? 'Workflow needs more data' : '工作流需要补充数据')
        : (state.language === 'en' ? 'Workflow failed' : '工作流执行失败'),
      'failed',
    );
    addMessage('assistant', error.message, 'ui:workflow');
  } finally {
    finishDatasetAction();
  }
}
function updateFigureTypeHint() {
  const item = state.figureTypes.find(value => value.id === $('figureTypeSelect').value);
  if (item) {
    const english = {
      hic_triangle:'Triangular Hi-C contact map for regional chromatin structure.', hic_square:'Square Hi-C contact matrix.',
      hic_multi:'Side-by-side square comparison of exactly two selected Hi-C samples.', hic_triangle_multi:'FOXJ1-style mirrored triangular comparison of exactly two selected Hi-C samples; tracks are optional.', compartment:'A/B compartment heatmap with the E1 track.',
      compartment_saddle:'A/B compartment interaction saddle plot.', tad_insulation:'Hi-C map with TAD/insulation annotations.', tad_boundary_pileup:'Aggregate signal around TAD boundaries.', loop_heatmap:'Hi-C map with loop calls.', loop_apa:'Aggregate peak analysis of loop calls.'
    };
    $('figureTypeHint').textContent = state.language === 'en' ? (english[item.id] || contextFigureDescription(item)) : item.description;
  } else $('figureTypeHint').textContent = state.language === 'en' ? 'Choose a visualization to begin.' : '请选择要生成的图形。';
  syncFigureTypeTrigger();
}
function localizedApiError(detail, status) {
  const code = Number.isInteger(status) ? ` (HTTP ${status})` : '';
  const value = typeof detail === 'string' ? detail : '';
  if (state.language !== 'en' || !/[\u3400-\u9fff]/.test(value)) return value || (state.language === 'en' ? `Request failed${code}.` : `请求失败${code}。`);
  if (/已授权目录|未授权|授权/.test(value)) return 'This directory is not authorized. Authorize it and try again.';
  if (/共同分辨率|分辨率/.test(value)) return 'The selected files do not share the requested resolution. Check the resolution and file selection.';
  if (/找不到|不存在|没有找到/.test(value)) return 'The requested file, session, or resource was not found. Check the path or selection.';
  if (/每个.*样本|配对|对应/.test(value)) return 'Each sample needs its matching companion file. Check the sample pairings.';
  if (/缺少|至少需要|请选择/.test(value)) return 'Required input is missing. Check the selected files and figure requirements.';
  if (/不支持|无效|不能/.test(value)) return 'The request contains an unsupported or invalid setting. Review the figure parameters.';
  return `The server could not complete the request${code}. Review the selected files and settings.`;
}
async function api(path, options={}) {
  const response = await fetch(path, {...options, headers:{'Content-Type':'application/json', 'Accept-Language':state.language, ...(options.headers || {})}});
  let data = {};
  try { data = await response.json(); } catch (_) { data = {}; }
  if (!response.ok) {
    const versionMismatch = response.status === 404 && path.includes('/workflow');
    const error = new Error(versionMismatch
      ? (state.language === 'en' ? 'The page is newer than the running server. Restart CFIZZ Agent, then refresh the page.' : '当前网页比正在运行的服务端新。请重启 CFIZZ Agent 服务，然后刷新页面。')
      : localizedApiError(data.detail, response.status));
    error.status = response.status;
    error.originalDetail = data.detail;
    error.versionMismatch = versionMismatch;
    throw error;
  }
  return data;
}
async function loadLayoutControls(sessionId, versionId) {
  const language = state.language;
  try {
    const data = await api(`/api/sessions/${sessionId}/parameters`);
    if (state.session?.session_id !== sessionId || state.session?.version_id !== versionId || state.language !== language) return;
    const labels = {
      width_cm:['绘图区宽度 (cm)', 'Plot width (cm)'],
      'style.plot_size':['热图尺寸 (cm)', 'Heatmap size (cm)'],
      'workflow_options.plot_size':['单个热图尺寸 (cm)', 'Panel size (cm)'],
      left_margin_cm:['左边距 (cm)', 'Left margin (cm)'],
      right_margin_cm:['右边距 (cm)', 'Right margin (cm)'],
      gap_cm:['轨道间距 (cm)', 'Track gap (cm)'],
      font_size:['字体 (pt)', 'Font size (pt)'],
    };
    const container = $('layoutParameterControls');
    container.replaceChildren();
    const nativeWidth = data.parameters.some(item => item.target_kind === 'layout' && item.parameter === 'width_cm' && !item.read_only);
    for (const parameter of data.parameters.filter(item => labels[item.parameter] && !item.read_only
        && (item.target_kind === 'layout' || (!nativeWidth && item.parameter.endsWith('.plot_size'))))) {
      const label = document.createElement('label');
      label.textContent = labels[parameter.parameter][language === 'en' ? 1 : 0];
      const input = document.createElement('input');
      input.type = 'number'; input.step = '0.1'; input.required = true;
      input.min = parameter.minimum; input.max = parameter.maximum;
      input.value = parameter.current_value ?? parameter.default_value;
      input.name = parameter.parameter;
      input.dataset.targetKind = parameter.target_kind;
      if (parameter.target_id) input.dataset.targetId = parameter.target_id;
      input.defaultValue = input.value;
      label.append(input); container.append(label);
    }
    const tadLabels = {
      window_size: ['TAD 窗口', 'TAD window'],
      boundary_cmap: ['边界色图', 'Boundary palette'],
      boundary_alpha: ['边界不透明度', 'Boundary opacity'],
    };
    const tadPrefix = data.figure_type === 'tad_insulation' ? 'style.' :
      data.figure_type === 'tad_multi' ? 'workflow_options.' : null;
    for (const param of data.parameters) {
      if (!tadPrefix || param.read_only || !param.parameter.startsWith(tadPrefix)) continue;
      const key = param.parameter.slice(tadPrefix.length);
      if (!Object.hasOwn(tadLabels, key)) continue;
      const value = param.current_value ?? param.default_value;
      const label = document.createElement('label');
      label.textContent = tadLabels[key][language === 'en' ? 1 : 0];
      let input;
      if (key === 'window_size' || key === 'boundary_cmap') {
        input = document.createElement('select');
        if (key === 'window_size') {
          if (!param.enum?.length) continue;
          for (const bp of param.enum) input.add(new Option((bp / 1000) + ' kb', bp));
        } else {
          for (const name of new Set([value, 'Blues_r', 'Blues', 'Reds', 'Greens', 'Purples', 'Greys']))
            input.add(new Option(name, name));
          input.dataset.string = 'true';
        }
      } else {
        input = document.createElement('input');
        if (key === 'boundary_alpha') {
          input.type = 'number'; input.min = 0; input.max = 1; input.step = 'any';
        } else {
          input.type = /^#[0-9a-f]{6}$/i.test(value) ? 'color' : 'text';
          input.dataset.string = 'true';
        }
      }
      input.required = true;
      input.name = param.parameter;
      input.dataset.targetKind = param.target_kind;
      if (param.target_id) input.dataset.targetId = param.target_id;
      input.value = value;
      input.defaultValue = input.value;
      label.append(input); container.append(label);
    }
    const smallMargins = data.parameters.some(item => item.target_kind === 'layout' && ['left_margin_cm','right_margin_cm'].includes(item.parameter) && Number(item.current_value) < 1);
    $('marginNotice').hidden = !smallMargins;
    $('marginNotice').textContent = language === 'en' ? 'Small margins may clip labels or colorbars. Increase the corresponding margin if content is cut off.' : '边距较小时标签或色条可能被裁切；若显示不全，请增大对应边距。';
    const shared = data.parameters.find(item => item.parameter === 'shared_color_scale');
    $('sharedScaleStatus').replaceChildren();
    if (shared) {
      const label = document.createElement('label');
      const input = document.createElement('input');
      input.type = 'checkbox'; input.id = 'sharedColorScale';
      input.checked = shared.current_value ?? shared.default_value;
      label.append(input, document.createTextNode(language === 'en' ? ' Shared heatmap color scale' : ' 共享热图色标'));
      $('sharedScaleStatus').append(label);
      input.defaultChecked = input.checked;
    }
    const mask = data.parameters.find(item => item.parameter === 'mask_diagonal');
    if (mask && supportsDiagonalMask(state.session.spec)) {
      const label = document.createElement('label');
      const input = document.createElement('input');
      input.type = 'checkbox';
      input.name = 'mask_diagonal';
      input.defaultChecked = Boolean(mask.current_value);
      label.append(input, document.createTextNode(language === 'en'
        ? 'Mask diagonal (2 bins on each side)' : '遮罩主对角线及两侧各 2 个 bin'));
      container.append(label);
    }
    const canvas = data.parameters.find(item => item.target_kind === 'export' && item.parameter === 'preserve_canvas');
    if (canvas) {
      const label = document.createElement('label');
      const input = document.createElement('input');
      input.type = 'checkbox';
      input.name = 'preserve_canvas';
      input.defaultChecked = Boolean(canvas.current_value);
      label.append(input, document.createTextNode(language === 'en'
        ? 'Keep original canvas size (edge labels may be clipped)'
        : '保留原始画布尺寸（边缘文字可能被裁切）'));
      container.append(label);
    }
    const actions = document.createElement('div');
    const formats = document.createElement('fieldset');
    const legend = document.createElement('legend');
    legend.textContent = language === 'en' ? 'Export formats' : '导出格式';
    formats.append(legend);
    const selected = state.session.spec.export.formats;
    for (const fmt of ['svg','png','pdf']) {
      const label = document.createElement('label');
      const box = document.createElement('input');
      box.type = 'checkbox'; box.name = 'formats'; box.value = fmt;
      box.defaultChecked = selected.includes(fmt);
      label.append(box, fmt.toUpperCase());
      formats.append(label);
    }
    container.append(formats);
    const apply = document.createElement('button');
    apply.type = 'button'; apply.id = 'applyLayout';
    apply.textContent = language === 'en' ? 'Apply layout' : '应用版式';
    const reset = document.createElement('button');
    reset.type = 'button'; reset.textContent = language === 'en' ? 'Discard edits' : '放弃修改';
    const fields = [...container.querySelectorAll('input, select'), ...$('sharedScaleStatus').querySelectorAll('input')];
    const changed = field => {
      if (field.type === 'checkbox') return field.checked !== field.defaultChecked;
      if (field.dataset.string) return field.value !== field.defaultValue;
      return field.value === '' || Number(field.value) !== Number(field.defaultValue);
    };
    const sync = () => {
      reset.disabled = !fields.some(changed);
      apply.disabled = reset.disabled || !formats.querySelector('input:checked');
    };
    fields.forEach(field => field.addEventListener('input', sync));
    reset.onclick = () => {
      fields.forEach(field => {
        if (field.type === 'checkbox') field.checked = field.defaultChecked;
        else field.value = field.defaultValue;
      });
      sync();
    };
    apply.onclick = async () => {
      if (apply.disabled || state.sessionId !== sessionId || state.session?.version_id !== versionId) return;
      if (!fields.every(field => field.reportValidity())) return;
      const operations = fields.filter(field => field.name !== "formats" && changed(field)).map(field => field.type === 'checkbox'
        ? {op:'update', target_kind:field.name === 'preserve_canvas' ? 'export' : 'analysis',
           field:field.name || 'shared_color_scale', value:field.checked}
        : {op:'update', target_kind:field.dataset.targetKind, target_id:field.dataset.targetId,
           field:field.name, value:field.dataset.string ? field.value : Number(field.value)});
      if (fields.some(field => field.name === 'formats' && changed(field))) {
        operations.push({op:'update', target_kind:'export', field:'formats',
          value:[...formats.querySelectorAll('input:checked')].map(box => box.value)});
      }
      if (!operations.length) return;
      const windowEdit = operations.find(op => op.field.endsWith('.window_size'));
      if (windowEdit && !window.confirm(language === 'en'
          ? `Change the TAD window to ${windowEdit.value / 1000} kb and redraw?`
          : `将 TAD 窗口改为 ${windowEdit.value / 1000} kb 并重新绘图？`)) return;
      fields.forEach(field => field.disabled = true);
      apply.disabled = reset.disabled = true;
      try {
        const payload = await api(`/api/sessions/${sessionId}/patch`, {
          method:'POST', body:JSON.stringify({patch:{summary:apply.textContent, operations}, render:true})
        });
        if (state.sessionId !== sessionId || state.session?.version_id !== versionId) return;
        updateSession(payload);
        if (payload.job) watchJob(payload.job);
      } catch(error) {
        fields.forEach(field => field.disabled = false);
        sync();
        addMessage('assistant', error.message, 'ui:layout');
      }
    };
    sync();
    actions.append(apply, reset);
    container.append(actions);
    $('loopPreset').hidden = !['loop_multi','loop_integrated','loop_integrated_multi'].includes(data.figure_type);
    const layers = (state.session.spec.panels || []).flatMap(panel => panel.layers || []);
    const yTargets = new Set(data.parameters.filter(item => item.parameter === 'style.y_scale_group').map(item => item.target_id));
    $('comparisonPreset').hidden = !(shared && layers.filter(layer => layer.kind === 'hic' && layer.visible !== false).length >= 2) && layers.filter(layer => yTargets.has(layer.id) && layer.visible !== false).length < 2;
  } catch(error) {
    if (state.session?.session_id === sessionId && state.session?.version_id === versionId) $('layoutParameterControls').textContent = error.message;
  }
}

function formatUploadBytes(value) {
  const bytes = Math.max(0, Number(value) || 0);
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(2)} GiB`;
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MiB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${bytes} B`;
}
function localUploadSuffix(name) {
  const match = String(name || '').toLowerCase().match(/(\.[^.\/\\]+)$/);
  return match ? match[1] : '';
}
function setLocalUploadProgress(title, detail='', loaded=0, total=0, failed=false) {
  const panel = $('localUploadProgress');
  const percent = total > 0 ? Math.min(100, Math.max(0, Math.round(loaded / total * 100))) : (loaded ? 100 : 0);
  panel.hidden = false;
  panel.classList.toggle('error', failed);
  $('localUploadTitle').textContent = title;
  $('localUploadDetail').textContent = detail;
  $('localUploadPercent').textContent = `${percent}%`;
  $('localUploadBar').value = percent;
  $('localUploadBar').textContent = `${percent}%`;
}
function uploadLocalChunk(sessionId, uploadId, file, relativePath, start, end, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', `/api/datasets/uploads/${encodeURIComponent(sessionId)}/${encodeURIComponent(uploadId)}/files`);
    xhr.setRequestHeader('Content-Type', 'application/octet-stream');
    xhr.setRequestHeader('x-relative-path', encodeURIComponent(relativePath));
    xhr.setRequestHeader('x-file-size', String(file.size));
    xhr.setRequestHeader('x-chunk-offset', String(start));
    xhr.setRequestHeader('Accept-Language', state.language);
    xhr.upload.addEventListener('progress', event => {
      if (event.lengthComputable) onProgress(Math.min(end - start, event.loaded));
    });
    xhr.addEventListener('load', () => {
      let payload = {};
      try { payload = JSON.parse(xhr.responseText || '{}'); } catch (_) { /* handled below */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(payload);
      else reject(new Error(payload.detail || `Upload failed (HTTP ${xhr.status})`));
    });
    xhr.addEventListener('error', () => reject(new Error(state.language === 'en' ? 'The upload connection was interrupted.' : '上传连接中断，请检查网络后重试。')));
    xhr.addEventListener('abort', () => reject(new Error(state.language === 'en' ? 'Upload cancelled.' : '上传已取消。')));
    xhr.send(file.slice(start, end));
  });
}
async function importLocalDataset(fileList, selectionMode='files') {
  const allFiles = [...(fileList || [])];
  const entries = allFiles.map(file => ({
    file,
    relativePath: file.webkitRelativePath || file.name,
  })).filter(entry => LOCAL_UPLOAD_SUFFIXES.has(localUploadSuffix(entry.file.name)));
  const skipped = allFiles.length - entries.length;
  if (!entries.length) {
    setLocalUploadProgress(
      state.language === 'en' ? 'No supported data files selected' : '没有可导入的数据文件',
      state.language === 'en' ? 'Choose cool, mcool, BigWig, GTF/GFF, BED, BEDPE, TSV, TXT, or NPY files.' : '请选择 cool、mcool、BigWig、GTF/GFF、BED、BEDPE、TSV、TXT 或 NPY 文件。',
      0, 0, true,
    );
    return;
  }
  const totalBytes = entries.reduce((sum, entry) => sum + entry.file.size, 0);
  const sourceLabel = selectionMode === 'folder'
    ? (entries[0].relativePath.split('/')[0] || entries[0].file.name)
    : entries.length === 1
      ? entries[0].file.name
      : (state.language === 'en' ? `Local files · ${entries.length}` : `本机文件 · ${entries.length} 个`);
  const uploadId = `local_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
  const controls = [$('chooseLocalFiles'), $('chooseLocalFolder')];
  controls.forEach(button => { button.disabled = true; });
  setLocalUploadProgress(
    t('uploadPreparing'),
    `${t('localUploadSelection', entries.length, formatUploadBytes(totalBytes))}${skipped ? ` · ${t('localUploadSkipped', skipped)}` : ''}`,
    0, totalBytes,
  );
  try {
    await ensureChatSession();
    let completedBytes = 0;
    for (let index = 0; index < entries.length; index += 1) {
      const {file, relativePath} = entries[index];
      let offset = 0;
      do {
        const end = Math.min(file.size, offset + LOCAL_UPLOAD_CHUNK_BYTES);
        const title = t('localUploadFile', index + 1, entries.length, file.name);
        const detail = `${formatUploadBytes(completedBytes + offset)} / ${formatUploadBytes(totalBytes)}${skipped ? ` · ${t('localUploadSkipped', skipped)}` : ''}`;
        setLocalUploadProgress(title, detail, completedBytes + offset, totalBytes);
        await uploadLocalChunk(state.sessionId, uploadId, file, relativePath, offset, end, chunkLoaded => {
          setLocalUploadProgress(title, detail, completedBytes + offset + chunkLoaded, totalBytes);
        });
        offset = end;
      } while (offset < file.size);
      completedBytes += file.size;
    }
    setLocalUploadProgress(t('uploadScanning'), t('localUploadSelection', entries.length, formatUploadBytes(totalBytes)), totalBytes || 1, totalBytes || 1);
    const completed = await api(`/api/datasets/uploads/${encodeURIComponent(state.sessionId)}/${encodeURIComponent(uploadId)}/complete`, {method:'POST'});
    await scanDatasetPath(completed.path, {sourceLabel, selectFiles:selectionMode === 'files'});
    setLocalUploadProgress(t('localUploadComplete', completed.file_count), skipped ? t('localUploadSkipped', skipped) : sourceLabel, totalBytes || 1, totalBytes || 1);
  } catch (error) {
    setLocalUploadProgress(state.language === 'en' ? 'Upload failed' : '本机数据上传失败', error.message, 0, totalBytes, true);
    setStatus(state.language === 'en' ? 'Upload failed' : '上传失败', 'failed');
  } finally {
    controls.forEach(button => { button.disabled = false; });
  }
}
async function ensureChatSession() {
  if (state.sessionId) return state.session;
  if (!state.chatSessionPromise) {
    const sessionId = `chat_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
    state.chatSessionPromise = api('/api/sessions/blank', {
      method: 'POST',
      body: JSON.stringify({session_id: sessionId}),
    }).then(payload => {
      // A user may click “Load” before the background draft request returns.
      // Never let that late response replace a real data-backed session.
      if (!state.sessionId) {
        state.sessionId = payload.session_id;
        updateSession(payload);
        setChatEnabled(true);
        return payload;
      }
      return state.session;
    }).catch(error => {
      state.chatSessionPromise = null;
      setChatEnabled(false);
      throw error;
    });
  }
  return state.chatSessionPromise;
}
async function initializeChatSession() {
  try {
    await ensureChatSession();
  } catch (error) {
    setStatus(state.language === 'en' ? 'Chat unavailable' : '对话初始化失败', 'failed');
    addMessage('assistant', error.message, 'system:chat');
  }
}
async function checkServerCompatibility() {
  try {
    const health = await api('/api/health');
    if ((health.api_revision || 0) < EXPECTED_API_REVISION) {
      const message = state.language === 'en'
        ? 'The server is still running an older build. Restart CFIZZ Agent before creating figures.'
        : '当前服务端仍是旧版本，请先重启 CFIZZ Agent，再生成图形。';
      setStatus(state.language === 'en' ? 'Restart server' : '请重启服务', 'failed');
      const hint = $('workflowActionHint');
      hint.textContent = message;
      hint.hidden = false;
    }
  } catch (_) {}
}
async function loadPlannerStatus() {
  try {
    const catalog = await api('/api/planners');
    applyPlannerCatalog(catalog);
  } catch (_) {
    $('plannerBadge').textContent = t('unknownStatus');
    $('plannerHint').textContent = state.language === 'en' ? 'Could not load the API configuration.' : '无法读取 API 配置。';
  }
}
function applyPlannerCatalog(catalog, preferredProvider=null) {
  state.planners = catalog.providers;
  const select = $('plannerSelect');
  select.replaceChildren();
  for (const planner of state.planners) {
    const option = document.createElement('option');
    option.value = planner.id;
    const label = state.language === 'en' && planner.id === 'local' ? 'Local rules' : planner.label;
    option.textContent = planner.available ? `${label}${planner.model ? ` · ${planner.model}` : ''}` : (state.language === 'en' ? `${label} (not configured)` : `${label}（未配置）`);
    option.disabled = !planner.available;
    option.title = state.language === 'en' ? (planner.available ? '' : 'Not configured.') : (planner.reason || '');
    select.appendChild(option);
  }
  const requested = preferredProvider || catalog.default_provider;
  state.provider = state.planners.some(item => item.id === requested && item.available) ? requested : 'local';
  select.value = state.provider;
  updatePlannerDisplay();
  updateApiConfigDisplay();
}
function updatePlannerDisplay() {
  const planner = state.planners.find(item => item.id === state.provider);
  if (!planner) return;
  const badge = $('plannerBadge');
  badge.textContent = planner.mode === 'ai-assisted' ? `AI · ${planner.label}` : t('localRules');
  badge.classList.toggle('ai', planner.mode === 'ai-assisted');
  badge.title = state.language === 'en'
    ? (planner.mode === 'ai-assisted'
      ? 'Only sanitized figure structure and current parameters are sent to the model; file paths and raw data stay local.'
      : 'Local parsing; no data is sent to an external model.')
    : (planner.privacy || planner.reason || '');
  $('plannerHint').textContent = planner.mode === 'ai-assisted'
    ? (state.language === 'en' ? `AI interpretation · ${planner.label} ${planner.model}` : `AI 理解 · ${planner.label} ${planner.model}`)
    : (state.language === 'en' ? 'Local rules support common commands only.' : '本地规则仅支持常用指令。');
  $('settingsSummary').textContent = planner.mode === 'ai-assisted' ? `${planner.label} · AI` : (state.language === 'en' ? 'Local rules · limited' : '本地规则 · 有限能力');
}
function updateApiConfigDisplay() {
  const provider = $('apiProvider').value;
  const planner = state.planners.find(item => item.id === provider);
  const defaults = {deepseek:'deepseek-chat', openai:'gpt-5.6-terra'};
  $('apiModel').placeholder = planner?.model || defaults[provider];
  $('removeApiConfig').disabled = !planner?.available;
}
function setApiConfigStatus(text, kind='') {
  const target = $('apiConfigStatus');
  target.textContent = text;
  target.className = kind;
}
function reportAxisRanges(ranges) {
  const layers = state.session.spec.panels.flatMap(panel => panel.layers || []);
  const lines = Object.entries(ranges || {}).map(([group, range]) => {
    const tracks = layers.filter(layer => layer.style?.y_scale_group === group);
    const assay = tracks[0]?.style?.assay_group;
    const name = assay && !['signal','H3K'].includes(assay) && tracks.every(layer => layer.style.assay_group === assay)
      ? assay : tracks.map(layer => layer.label || layer.id).join(', ');
    return name ? name + ' ' + range.labels.join(' – ') : '';
  }).filter(Boolean);
  if (lines.length) addMessage('assistant', (state.language === 'en' ? 'Rendered Y-axis ranges' : '图中 Y 轴范围') + '\n' + lines.join('\n'), 'ui:axis-ranges');
}
function displayArtifacts(current, urls, url=null) {
  const png = urls.find(path => path.endsWith('.png'));
  const svg = urls.find(path => path.endsWith('.svg'));
  const pdf = urls.find(path => path.endsWith('.pdf'));
  const preview = png || svg;
  url = url || preview;
  if (preview) $('figureImage').src = url;
  else $('figureImage').removeAttribute('src');
  $('figureImage').dataset.previewFormat = png ? 'png' : svg ? 'svg' : 'pdf';
  state.previewSessionId = current.session_id;
  state.previewVersionId = current.version_id;
  state.previewSpecHash = current.spec_hash;
  $('figureImage').hidden = !preview;
  $('figurePreviewFrame').hidden = !preview;
  $('figureZoomControl').hidden = !preview;
  $('emptyState').hidden = true;
  $('pdfOnlyLink')?.remove();
  if (!preview) {
    const link = document.createElement('a');
    link.id = 'pdfOnlyLink';
    link.href = pdf;
    link.target = '_blank';
    link.rel = 'noopener';
    link.textContent = (state.language === 'en' ? 'Open exported PDF' : '打开已导出的 PDF') + ' · ' + current.version_id;
    $('emptyState').after(link);
  }
  $('canvas').classList.toggle('empty', !preview);
  $('previewQuality').textContent = preview ? `${t(png ? 'rasterPreview' : 'vectorPreview')} · ${current.version_id}` : '';
  $('previewQuality').hidden = !preview;
  if (svg) { $('svgDownload').href=svg + '?download=true'; $('svgDownload').classList.remove('disabled'); }
  if (png) { $('pngDownload').href=png + '?download=true'; $('pngDownload').classList.remove('disabled'); }
  if (pdf) { $('pdfDownload').href=pdf + '?download=true'; $('pdfDownload').classList.remove('disabled'); }
}

async function watchJob(job, showAxisRanges = false) {
  if (!job) return;
  const previousPreviewVisible = !$('figureImage').hidden && Boolean($('figureImage').getAttribute('src'));
  state.activeJob = job.job_id;
  state.activeJobInfo = null;
  updateDatasetSelectionSummary(false);
  $('previewQuality').hidden = true;
  for (const id of ['svgDownload','pngDownload','pdfDownload']) {
    $(id).href = '#'; $(id).classList.add('disabled');
  }
  state.renderStartedAt = Date.now();
  const saddle = state.session?.spec?.figure_type === 'compartment_saddle';
  setStatus(t('rendering'), 'running', saddle
    ? (state.language === 'en' ? 'Computing a genome-wide Saddle at the E1 resolution…' : '正在按 E1 分辨率计算全基因组 Saddle……')
    : (state.language === 'en' ? 'Task submitted; waiting for the CFIZZ renderer…' : '任务已提交，正在等待绘图引擎……'));
  updateRenderProgress(job);
  const markPreviousPreview = (reason='failed') => {
    if (!previousPreviewVisible) return;
    $('previewQuality').textContent = reason === 'cancelled'
      ? (state.language === 'en' ? 'Previous figure · new build cancelled' : '上一版本 · 新生成已取消')
      : (state.language === 'en' ? 'Previous figure · latest build failed' : '上一版本 · 本次生成失败');
    $('previewQuality').hidden = false;
  };
  try {
    while (state.activeJob === job.job_id) {
      const current = await api(`/api/jobs/${job.job_id}`);
      if (state.activeJob !== job.job_id) return;
      if (state.sessionId !== current.session_id || !matchesRevision(current, state.session)) {
        state.activeJob = state.activeJobInfo = null;
        setStatus(t('waiting'));
        updateDatasetSelectionSummary(false);
        return;
      }
      if (current.status === 'queued') setStatus(t('queued'), 'running', renderStageDetail('queued', current));
      if (current.status === 'running') setStatus(t('drawing'), 'running', renderStageDetail(current.stage, current));
      if (current.status === 'cancelling') setStatus(t('cancelling'), 'running', t('stoppingRender'));
      if (current.status !== 'succeeded') updateRenderProgress(current);
      if (current.status === 'succeeded') {
        if (current.warnings?.length) {
          $('marginNotice').hidden = false;
          $('marginNotice').textContent = state.language === 'en'
            ? current.warnings.join(' ')
            : '检测到标签或色条文字超出画布。请增大边距、减小字号或缩短标签。';
          addMessage('assistant', $('marginNotice').textContent, 'render:layout-warning');
        }
        const preview = current.artifact_urls.find(path => path.endsWith('.png'))
          || current.artifact_urls.find(path => path.endsWith('.svg'));
        const pdf = current.artifact_urls.find(path => path.endsWith('.pdf'));
        if (!preview && !pdf) throw new Error(state.language === 'en' ? 'The renderer returned no figure artifact.' : '绘图引擎没有返回图形产物。');
        const url = `${preview || pdf}?t=${Date.now()}`;
        if (preview) {
          const image = new Image();
          image.src = url;
          await image.decode();
        } else {
          const response = await fetch(url, {method:'GET'});
          if (!response.ok || !(await response.blob()).size) throw new Error(t('failed'));
        }
        if (state.activeJob !== job.job_id) return;
        if (state.sessionId !== current.session_id || !matchesRevision(current, state.session)) {
          state.activeJob = state.activeJobInfo = null;
          setStatus(t('waiting'));
          updateDatasetSelectionSummary(false);
          return;
        }
        displayArtifacts(current, current.artifact_urls, url);
        if (showAxisRanges) reportAxisRanges(current.axis_ranges);
        setStatus(t('completed'), 'success');
        $('canvas').classList.remove('just-completed'); void $('canvas').offsetWidth; $('canvas').classList.add('just-completed');
        state.activeJob=null;
        state.activeJobInfo=null;
        updateDatasetSelectionSummary(false);
        return;
      }
      if (current.status === 'failed') {
        setStatus(t('failed'), 'failed');
        addMessage('assistant', localizedApiError(current.error));
        markPreviousPreview();
        state.activeJob=null;
        state.activeJobInfo=null;
        updateDatasetSelectionSummary(false);
        return;
      }
      if (current.status === 'cancelled') {
        markPreviousPreview('cancelled');
        state.activeJob=null;
        state.activeJobInfo=null;
        setStatus(t('cancelled'), 'cancelled');
        updateDatasetSelectionSummary(false);
        return;
      }
      await new Promise(resolve => setTimeout(resolve, 800));
    }
  } catch (error) {
    if (state.activeJob === job.job_id) {
      state.activeJob = null;
      state.activeJobInfo = null;
      setStatus(t('failed'), 'failed');
      addMessage('assistant', error.message || (state.language === 'en' ? 'Could not read render status.' : '无法读取绘图任务状态。'));
      markPreviousPreview();
      updateDatasetSelectionSummary(false);
    }
  }
}
async function cancelActiveRender() {
  const jobId = state.activeJob;
  if (!jobId) return;
  const button = $('cancelRender');
  button.disabled = true;
  button.textContent = t('cancelling');
  setStatus(t('cancelling'), 'running', t('stoppingRender'));
  if (state.activeJobInfo) updateRenderProgress({...state.activeJobInfo, status:'cancelling', stage:'cancelling', cancellable:true});
  try {
    const current = await api(`/api/jobs/${jobId}/cancel`, {method:'POST'});
    updateRenderProgress(current);
  } catch (error) {
    button.disabled = false;
    button.textContent = t('cancelRender');
    addMessage('assistant', error.message || (state.language === 'en' ? 'Could not cancel the build.' : '无法取消当前绘图任务。'));
  }
}
$('cancelRender').addEventListener('click', cancelActiveRender);
$('chatTab').addEventListener('click', () => switchSidebar('chat'));
$('settingsTab').addEventListener('click', () => switchSidebar('settings'));
$('openContextDataDialog').addEventListener('click', openDataManagementDialog);
$('chooseLocalFiles').addEventListener('click', () => $('localDatasetFiles').click());
$('chooseLocalFolder').addEventListener('click', () => $('localDatasetFolder').click());
$('localDatasetFiles').addEventListener('change', async event => {
  const input = event.currentTarget;
  await importLocalDataset(input.files, 'files');
  input.value = '';
});
$('localDatasetFolder').addEventListener('change', async event => {
  const input = event.currentTarget;
  await importLocalDataset(input.files, 'folder');
  input.value = '';
});
$('usagePanel').addEventListener('toggle', () => {
  if ($('usagePanel').open) loadSessionUsage();
});
$('openApiDialog').addEventListener('click', () => {
  openDialog('apiDialog', 'plannerSelect');
  if ($('usagePanel').open) loadSessionUsage();
});
$('openFigureTypeDialog').addEventListener('click', () => {
  updateWorkflowReadiness();
  openDialog('figureTypeDialog');
  requestAnimationFrame(() => {
    const body = $('figureTypeDialog').querySelector('.figure-dialog-body');
    const current = $('figureTypeChoices').querySelector('.current:not(:disabled)');
    if (body && current) body.scrollTop = Math.max(0, current.offsetTop - body.offsetTop - 18);
    current?.focus({preventScroll:true});
  });
});
$('addOverlays').onclick = () => {
  const {spec, version_id, session_id} = state.session;
  const english = state.language === 'en';
  const form = $('overlayForm'), rows = $('overlayRows'), confirm = $('confirmOverlays'), apply = $('applyOverlays');
  rows.replaceChildren();
  confirm.checked = false;
  apply.disabled = true;
  apply.textContent = english ? 'Apply overlays' : '应用标注';
  $('overlayError').textContent = '';
  const layers = spec.panels.flatMap(panel => panel.layers).filter(layer => layer.kind === 'hic' && layer.visible !== false);
  const files = [...new Map([...spec.data_sources, ...contextUsableFiles()].map(file => [file.path, file])).values()];
  const controls = [];
  for (const [role, title] of [['insulation','TAD · Insulation'], ['loops','Loop · BEDPE']]) {
    const options = files.filter(file => file.role === role);
    const box = document.createElement('fieldset');
    const heading = document.createElement('legend');
    heading.textContent = title;
    box.append(heading);
    if (!options.length) {
      box.append(english ? 'Import matching files in the right pane first.' : '请先从右侧导入对应文件。');
    } else for (const layer of layers) {
      const source = spec.data_sources.find(file => file.id === layer.source_id);
      const label = document.createElement('label');
      const select = document.createElement('select');
      label.append(layer.label || source.sample || source.label || layer.id, select);
      select.add(new Option(english ? 'Keep current settings' : '保持原设置', ''));
      for (const file of options) {
        const option = new Option(contextPickerPath(file.path).split('/').slice(-2).join('/'), file.path);
        option.title = file.path;
        select.add(option);
      }
      controls.push({role, layer, select});
      box.append(label);
    }
    rows.append(box);
  }
  $('overlayHint').textContent = english
    ? 'Select one file per sample for each overlay you want to change. Leave the other group unchanged.'
    : '每种要修改的标注都需为所有样本选择文件。其余标注保持原设置。';
  const check = () => {
    const chosen = controls.filter(c => c.select.value);
    const complete = [...new Set(chosen.map(c => c.role))].every(role => chosen.filter(c => c.role === role).length === layers.length);
    const unique = new Set(chosen.map(c => c.select.value)).size === chosen.length;
    $('overlayError').textContent = !unique ? (english ? 'Choose different files for each sample.' : '不同样本不能使用同一份标注文件。')
      : !complete ? (english ? 'Complete all sample pairings.' : '请补全所有样本的配对。') : '';
    apply.disabled = !chosen.length || !complete || !unique || !confirm.checked;
  };
  form.onchange = event => {
    if (event.target !== confirm) confirm.checked = false;
    check();
  };
  form.onsubmit = async event => {
    event.preventDefault();
    if (apply.disabled) return;
    const bindings = Object.fromEntries(layers.map(layer => [layer.id, {}]));
    for (const {role, layer, select} of controls) if (select.value) bindings[layer.id][role] = select.value;
    apply.disabled = true;
    try {
      const payload = await api(`/api/sessions/${session_id}/overlays`, {
        method:'POST', body:JSON.stringify({version_id, bindings, confirmed:confirm.checked})
      });
      $('overlayDialog').close();
      if (state.sessionId !== session_id || state.session?.version_id !== version_id) return;
      updateSession(payload);
      if (payload.job) {
        const summaries = [];
        for (const layer of payload.spec.panels.flatMap(panel => panel.layers)) {
          const selection = bindings[layer.id];
          if (!selection) continue;
          const style = layer.style;
          const source = payload.spec.data_sources.find(item => item.id === layer.source_id);
          const parts = [layer.label || source?.sample || layer.id];
          if (selection.insulation) {
            parts.push(`TAD ${style.window_size / 1000} kb · ${style.boundary_cmap} · α ${style.boundary_alpha}`);
          }
          if (selection.loops) {
            parts.push(`Loop ${style.loop_color} · ${english ? 'size' : '大小'} ${style.loop_size} · α ${style.loop_alpha}`);
          }
          summaries.push(parts.join(' · '));
        }
        addMessage('assistant', summaries.join('\n'), 'ui:overlay-settings');
        watchJob(payload.job);
      }
      else addMessage('assistant', english ? 'These overlays are already applied.' : '当前图已使用这些标注文件。');
    } catch (error) {
      $('overlayError').textContent = error.message;
      confirm.checked = false;
    }
  };
  $('overlayDialog').showModal();
};
document.querySelectorAll('[data-dialog-close]').forEach(button => {
  button.addEventListener('click', () => closeDialog(button.dataset.dialogClose));
});
document.querySelectorAll('dialog.settings-dialog').forEach(dialog => {
  dialog.addEventListener('click', event => {
    if (event.target === dialog) closeDialog(dialog.id);
  });
  dialog.addEventListener('close', () => {
    if (dialog.id === 'figureTypeDialog') closeWorkflowConfigurator();
    if (dialog.id === 'dataDialog') updateDatasetRegionControl();
    if (dialog.id === 'contextFileDialog') state.contextDraftSelection = null;
    if (!document.querySelector('dialog[open]')) document.body.classList.remove('dialog-open');
  });
});
$('historyButton').addEventListener('click', () => { $('historyPanel').hidden = !$('historyPanel').hidden; });
$('closeHistory').addEventListener('click', () => { $('historyPanel').hidden = true; });
async function restoreVersion(versionId) {
  if (!state.sessionId) return;
  try {
    $('historyPanel').hidden = true;
    setStatus(state.language === 'en' ? `Restoring ${versionId}` : `正在恢复 ${versionId}`, 'running', state.language === 'en' ? 'Loading the saved settings and rendering again…' : '正在载入历史参数并重新生成图形……');
    const payload = await api(`/api/sessions/${state.sessionId}/restore/${versionId}`, {method:'POST'});
    updateSession(payload);
    addMessage('assistant', state.language === 'en' ? `Restored ${versionId}.` : `已恢复到 ${versionId}：${payload.history.find(item => item.current)?.summary || '历史版本'}。`);
    watchJob(payload.job);
  } catch(error) { setStatus(state.language === 'en' ? 'Restore failed' : '恢复失败', 'failed'); addMessage('assistant', error.message); }
}
$('demoButton').addEventListener('click', async () => {
  try {
    setStatus(state.language === 'en' ? 'Loading example' : '正在载入示例','running',state.language === 'en' ? 'Reading FOXJ1 example data and building the first figure…' : '正在读取 FOXJ1 示例数据并建立第一版图形……');
    const payload = await api('/api/sessions/demo', {method:'POST', body:JSON.stringify({session_id:'foxj1_web'})});
    state.sessionId=payload.session_id; updateSession(payload);
    $('chatInput').disabled=false; $('chatForm').querySelector('button').disabled=false;
    addMessage('assistant', state.language === 'en'
      ? 'The FOXJ1 multi-omics example is ready. You can now adjust its region, tracks, or visual style in this chat.'
      : 'FOXJ1 多组学示例已载入。现在可以在对话中调整区域、轨道或视觉样式。');
    watchJob(payload.job);
  } catch(error) { setStatus(state.language === 'en' ? 'Load failed' : '载入失败'); addMessage('assistant', error.message); }
});
$('dataForm').addEventListener('submit', async (event) => {
  event.preventDefault();
  const path = $('dataPath').value.trim();
  if (!path) return;
  await scanDatasetPath(path);
});
function datasetRoleLabel(role) {
  const labels = state.language === 'en'
    ? {hic:'Hi-C', signal:'BigWig signal', gene_annotation:'Gene annotation', intervals:'BED intervals', loops:'Loops', compartment:'Compartment/E1', insulation:'Insulation', boundaries:'TAD boundaries', oe:'Observed/Expected'}
    : {hic:'Hi-C', signal:'BigWig 信号', gene_annotation:'基因注释', intervals:'BED 区间', loops:'Loop', compartment:'Compartment/E1', insulation:'Insulation', boundaries:'TAD 边界', oe:'Observed/Expected'};
  return labels[role] || role;
}
function selectedDatasetPaths() {
  return [...document.querySelectorAll('#datasetFiles input[data-dataset-path]:checked')].map(input => input.dataset.datasetPath);
}
function contextSelectedDatasetPaths() {
  const files = contextUsableFiles();
  const available = new Set(files.map(file => datasetPathKey(file.path)));
  if (!Array.isArray(state.contextSelectedPaths)) state.contextSelectedPaths = selectedDatasetPaths();
  state.contextSelectedPaths = state.contextSelectedPaths.filter(path => available.has(datasetPathKey(path)));
  return [...state.contextSelectedPaths];
}
function projectedDatasetPathsForFigure(item, seedPaths=null, candidatePaths=null) {
  const candidateKeys = Array.isArray(candidatePaths) ? new Set(candidatePaths.map(datasetPathKey)) : null;
  const files = (state.datasetScan?.scan?.files || []).filter(file => (
    file.usable
    && workflowRelevantRoles(item).has(file.role)
    && fileSupportsRole(file, file.role)
    && (!candidateKeys || candidateKeys.has(datasetPathKey(file.path)))
  ));
  const selected = new Set((seedPaths || selectedDatasetPaths()).map(datasetPathKey));
  let projected = files.filter(file => selected.has(datasetPathKey(file.path)));
  const contract = item?.input_contract || {};
  const anchorRole = contract.pairing?.anchor_role || 'hic';
  const rules = Object.entries(contract.roles || {}).sort(([left], [right]) => (
    left === anchorRole ? -1 : right === anchorRole ? 1 : 0
  ));
  const filesForRole = role => files.filter(file => file.role === role);
  const projectedForRole = role => projected.filter(file => file.role === role);

  for (const [role, rule] of rules) {
    const multiplier = rule.per_anchor ? projectedForRole(anchorRole).length : 1;
    const minimum = Number(rule.min || 0) * multiplier;
    const maximum = rule.max == null ? null : Number(rule.max) * multiplier;
    let chosen = projectedForRole(role);
    if (maximum != null && chosen.length > maximum) {
      const keep = new Set(chosen.slice(0, maximum).map(file => datasetPathKey(file.path)));
      projected = projected.filter(file => file.role !== role || keep.has(datasetPathKey(file.path)));
      chosen = projectedForRole(role);
    }
    for (const file of filesForRole(role)) {
      if (chosen.length >= minimum) break;
      if (!projected.includes(file)) {
        projected.push(file);
        chosen.push(file);
      }
    }
  }
  for (const choice of contract.any_of || []) {
    const roles = new Set(choice.roles || []);
    let count = projected.filter(file => roles.has(file.role)).length;
    for (const file of files.filter(value => roles.has(value.role))) {
      if (count >= Number(choice.min || 1)) break;
      if (!projected.includes(file)) {
        projected.push(file);
        count += 1;
      }
    }
  }
  return projected.map(file => file.path);
}
function currentFigureTypeItem() {
  return state.figureTypes.find(value => value.id === $('figureTypeSelect').value) || null;
}
function hicInputsForDataset() {
  const hicPaths = new Set((state.datasetScan?.scan?.files || []).filter(file => file.usable && file.role === 'hic').map(file => file.path));
  return [...document.querySelectorAll('#datasetFiles input[data-dataset-path]')].filter(input => hicPaths.has(input.dataset.datasetPath));
}
function selectedHicFiles(selectedPaths=null) {
  const selected = new Set((selectedPaths || selectedDatasetPaths()).map(datasetPathKey));
  return (state.datasetScan?.scan?.files || []).filter(file => file.usable && file.role === 'hic' && selected.has(datasetPathKey(file.path)));
}
function selectedCommonResolutions(selectedPaths=null) {
  const files = selectedHicFiles(selectedPaths);
  // Older scan payloads did not expose native grids. Do not block those
  // payloads in the browser; the authoritative server validator still checks
  // them before rendering.
  if (!files.length || files.some(file => !Array.isArray(file.resolutions) || !file.resolutions.length)) return null;
  const sets = files.map(file => new Set(file.resolutions.map(Number)));
  return [...sets.reduce((shared, values) => new Set([...shared].filter(value => values.has(value))))].sort((a, b) => a - b);
}
function updateDatasetResolutionControl() {
  const control = $('datasetResolution');
  const select = $('datasetResolutionSelect');
  const hint = $('datasetResolutionHint');
  if (!control || !select) return;
  const files = selectedHicFiles();
  const shared = selectedCommonResolutions();
  if (!files.length || shared === null) {
    control.hidden = true;
    select.disabled = false;
    return;
  }
  control.hidden = false;
  const previous = select.value;
  select.replaceChildren();
  const automatic = document.createElement('option');
  automatic.value = 'auto'; automatic.textContent = t('resolutionAuto'); select.appendChild(automatic);
  for (const value of shared) {
    const option = document.createElement('option');
    option.value = String(value); option.textContent = `${formatBp(value)} bp`;
    select.appendChild(option);
  }
  select.value = previous === 'auto' || shared.includes(Number(previous)) ? previous : 'auto';
  if (isGenomeWideSaddle()) {
    select.value = 'auto';
    select.disabled = true;
    hint.textContent = state.language === 'en'
      ? 'Saddle resolution follows the selected E1 table automatically.'
      : 'Saddle 分辨率由所选 E1 文件自动确定。';
    hint.classList.remove('error');
    return;
  }
  select.disabled = false;
  if (!shared.length) {
    hint.textContent = state.language === 'en'
      ? 'The checked Hi-C files have no shared resolution. Reduce the selection or add a matching matrix.'
      : '当前勾选的 Hi-C 没有共同分辨率，请减少样本或补充匹配的矩阵。';
    hint.classList.add('error');
  } else {
    hint.textContent = state.language === 'en'
      ? `Shared by ${files.length} checked Hi-C file${files.length === 1 ? '' : 's'}: ${shared.map(value => `${formatBp(value)} bp`).join(', ')}.`
      : `${files.length} 个已勾选 Hi-C 的共同分辨率：${shared.map(value => `${formatBp(value)} bp`).join('、')}。`;
    hint.classList.remove('error');
  }
}
function selectedResolutionValue() {
  if (isGenomeWideSaddle()) return null;
  const value = $('datasetResolutionSelect')?.value;
  return value && value !== 'auto' ? Number(value) : null;
}
function hicCardinality(item=currentFigureTypeItem()) {
  return item?.input_cardinality?.hic || null;
}
function cardinalityText(rule) {
  if (!rule) return state.language === 'en' ? 'compatible inputs' : '兼容数据';
  if (rule.max != null && rule.min === rule.max) return state.language === 'en' ? `exactly ${rule.min} Hi-C file${rule.min === 1 ? '' : 's'}` : `${rule.min} 个 Hi-C 文件`;
  if (rule.max == null) return state.language === 'en' ? `at least ${rule.min} Hi-C files` : `至少 ${rule.min} 个 Hi-C 文件`;
  return state.language === 'en' ? `${rule.min}–${rule.max} Hi-C files` : `${rule.min}–${rule.max} 个 Hi-C 文件`;
}
function figureRequirementText(item) {
  const contract = item?.input_contract || {};
  const parts = [];
  for (const [role, rule] of Object.entries(contract.roles || {})) {
    const minimum = Number(rule.min || 0);
    if (!minimum) continue;
    const label = state.language === 'en' ? datasetRoleLabel(role) : (rule.label || datasetRoleLabel(role));
    if (rule.per_anchor) {
      parts.push(state.language === 'en'
        ? `${minimum} ${label} per Hi-C`
        : `每个 Hi-C 配 ${minimum} 个 ${label} 文件`);
    } else {
      parts.push(state.language === 'en'
        ? `${minimum} ${label} file${minimum === 1 ? '' : 's'}`
        : `${minimum} 个 ${label} 文件`);
    }
  }
  for (const choice of contract.any_of || []) {
    const minimum = Number(choice.min || 1);
    const labels = (choice.roles || []).map(datasetRoleLabel).join(state.language === 'en' ? ' / ' : ' / ');
    parts.push(state.language === 'en' ? `${minimum} ${labels} file${minimum === 1 ? '' : 's'}` : `${minimum} 个 ${labels} 文件`);
  }
  return parts.join(state.language === 'en' ? ' + ' : ' + ') || cardinalityText(hicCardinality(item));
}
function readinessStatusText(readiness, selectionMismatch=false) {
  if (selectionMismatch) return state.language === 'en' ? 'Hi-C count mismatch' : 'Hi-C 数量不符';
  const issues = readiness?.issues || [];
  const missingLabels = [...new Set(issues.filter(issue => issue.kind === 'missing_role').map(issue => issue.label))];
  if (missingLabels.length) return state.language === 'en'
    ? `Missing ${missingLabels[0]}${missingLabels.length > 1 ? ` +${missingLabels.length - 1}` : ''}`
    : `缺少 ${missingLabels[0]}${missingLabels.length > 1 ? ` 等 ${missingLabels.length} 项` : ''}`;
  if (issues.some(issue => issue.kind === 'resolution')) return state.language === 'en' ? 'Resolution mismatch' : '分辨率不匹配';
  const excessive = issues.find(issue => issue.kind === 'too_many_role');
  if (excessive) return state.language === 'en' ? `Too many ${excessive.label}` : `${excessive.label} 选择过多`;
  return state.language === 'en' ? 'Needs attention' : '需要调整';
}
function hideFigureReadinessHint() {
  const hint = $('figureReadinessHint');
  if (hint) hint.hidden = true;
}
function updateFigureReadinessHint(readiness, selectionMismatch=false, rule=null) {
  const hint = $('figureReadinessHint');
  const message = $('figureReadinessMessage');
  const action = $('figureReadinessAction');
  if (!hint || !message || !action) return;
  if (readiness?.ready && !selectionMismatch) {
    hint.hidden = true;
    action.hidden = true;
    return;
  }
  const issues = readiness?.issues || [];
  const firstIssue = issues[0] || null;
  const selectionIssue = selectionMismatch && rule
    ? (selectedHicFiles().length < Number(rule.min || 0) ? 'missing_role' : 'too_many_role')
    : firstIssue?.kind || '';
  let text = selectionMismatch
    ? (state.language === 'en'
      ? `The Hi-C selection does not match this figure. Select ${cardinalityText(rule)} below.`
      : `Hi-C 选择数量不符合要求：需要 ${cardinalityText(rule)}，请在下方重新选择。`)
    : (state.language === 'en' ? `Missing: ${readiness?.missing || 'required input'}.` : `缺少：${readiness?.missing || '所需输入'}。`);
  let mode = 'files';
  let roles = [];
  if (!selectionMismatch && firstIssue?.kind === 'resolution') {
    mode = 'resolution';
    text += state.language === 'en' ? ' Choose Hi-C files with a shared resolution.' : '请选择具有共同分辨率的 Hi-C 文件。';
  } else {
    roles = firstIssue?.kind === 'any_of' ? firstIssue.roles : firstIssue?.role ? [firstIssue.role] : selectionMismatch ? ['hic'] : [];
    const selected = new Set(selectedDatasetPaths().map(datasetPathKey));
    const available = (state.datasetScan?.scan?.files || []).filter(file => (
      file.usable
      && (!roles.length || roles.includes(file.role))
      && fileSupportsRole(file, file.role)
      && !selected.has(datasetPathKey(file.path))
    ));
    const missingSelection = selectionMismatch && selectionIssue === 'missing_role';
    const missingContractInput = !selectionMismatch && ['missing_role','any_of','dataset'].includes(firstIssue?.kind);
    if ((missingSelection || missingContractInput) && !available.length) {
      mode = 'upload';
      text += state.language === 'en'
        ? ' No matching file was found in the imported sources; upload a supporting file.'
        : '当前导入的数据源中未识别到对应文件，请上传补充文件。';
    } else if (selectionIssue === 'too_many_role') {
      text += state.language === 'en' ? ' Remove the extra selection below.' : '请在下方取消多余文件。';
    } else {
      text += state.language === 'en' ? ' Select the matching file below.' : '请在下方选择对应文件。';
    }
  }
  message.textContent = text;
  action.dataset.mode = mode;
  action.dataset.roles = roles.join(',');
  action.dataset.issue = selectionIssue;
  action.textContent = mode === 'upload'
    ? t('uploadSupplement')
    : mode === 'resolution'
      ? (state.language === 'en' ? 'Review resolution' : '检查分辨率')
      : (state.language === 'en' ? 'Review file selection' : '查看文件选择');
  action.hidden = false;
  hint.hidden = false;
}
function enforceDatasetSelectionForFigure(preferredInput=null, fillMinimum=false) {
  const item = currentFigureTypeItem();
  const contract = item?.input_contract || {};
  const roleRules = contract.roles || {};
  const allowedRoles = workflowRelevantRoles(item);
  const inputs = [...document.querySelectorAll('#datasetFiles input[data-dataset-path]')];
  const fileFor = input => datasetFileByPath(input.dataset.datasetPath);

  for (const input of inputs) {
    const file = fileFor(input);
    const compatible = Boolean(
      file
      && (file.role === 'gene_annotation' || allowedRoles.has(file.role))
      && fileSupportsRole(file, file.role)
    );
    input.disabled = !compatible;
    if (!compatible) input.checked = false;
  }
  for (const [role, rule] of Object.entries(roleRules)) {
    const roleInputs = inputs.filter(input => !input.disabled && fileFor(input)?.role === role);
    let checked = roleInputs.filter(input => input.checked);
    if (rule.max != null && checked.length > Number(rule.max)) {
      const keep = [];
      if (preferredInput && checked.includes(preferredInput)) keep.push(preferredInput);
      for (const input of checked) {
        if (keep.length >= Number(rule.max)) break;
        if (!keep.includes(input)) keep.push(input);
      }
      const keepSet = new Set(keep);
      checked.forEach(input => { input.checked = keepSet.has(input); });
      checked = keep;
    }
    if (fillMinimum) {
      for (const input of roleInputs) {
        if (checked.length >= Number(rule.min || 0)) break;
        if (!input.checked) { input.checked = true; checked.push(input); }
      }
    }
  }
  if (fillMinimum) {
    for (const choice of contract.any_of || []) {
      const choiceInputs = inputs.filter(input => !input.disabled && (choice.roles || []).includes(fileFor(input)?.role));
      let count = choiceInputs.filter(input => input.checked).length;
      for (const input of choiceInputs) {
        if (count >= Number(choice.min || 1)) break;
        if (!input.checked) { input.checked = true; count += 1; }
      }
    }
  }
  updateDatasetSelectionSummary();
}
function selectedSourceIdsForSession(selectedPaths=null) {
  const normalise = value => String(value || '').replaceAll('\\', '/').toLowerCase();
  const selected = new Set((selectedPaths || selectedDatasetPaths()).map(normalise));
  if (!selected.size) return [];
  return (state.session?.spec?.data_sources || [])
    .filter(source => selected.has(normalise(source.path)))
    .map(source => source.id)
    .filter(Boolean);
}
function datasetPathKey(value) {
  return String(value || '').replaceAll('\\', '/').replace(/\/+$/, '').toLowerCase();
}
function cloneFileOverrides(overrides={}) {
  return Object.fromEntries(Object.entries(overrides || {}).map(([path, value]) => [path, {...value}]));
}
function activeDatasetSource() {
  return state.datasetSources.find(source => source.key === state.activeDatasetKey) || null;
}
function includedDatasetSources() {
  return state.datasetSources.filter(source => source.included !== false);
}
function datasetSourceLabel(source) {
  if (source?.label) return source.label;
  const compact = String(source?.path || '').replace(/[\\/]+$/, '');
  return compact.split(/[\\/]/).pop() || compact || (state.language === 'en' ? 'Data source' : '数据源');
}
function focusDatasetSourceFields(source) {
  if (!source) return;
  state.activeDatasetKey = source.key;
  $('dataPath').value = source.path;
  const referenceOption = [...$('referenceBuild').options].find(option => (
    !option.dataset.annotationPath && option.dataset.referenceBuild === source.referenceBuild
  ));
  if (referenceOption) $('referenceBuild').value = referenceOption.value;
  if (source.figureType && [...$('figureTypeSelect').options].some(option => option.value === source.figureType)) $('figureTypeSelect').value = source.figureType;
  updateReferenceBuildStatus();
  updateFigureTypeHint();
}
function combinedDatasetScan(sources) {
  const files = [];
  const seen = new Set();
  for (const source of sources) {
    for (const file of source.scan?.files || []) {
      const key = datasetPathKey(file.path);
      if (seen.has(key)) continue;
      seen.add(key);
      file.dataset_source_key = source.key;
      file.dataset_source_label = datasetSourceLabel(source);
      files.push(file);
    }
  }
  const usable = files.filter(file => file.usable);
  const roles = new Set(usable.map(file => file.role));
  let missing = [...new Set(sources.flatMap(source => source.scan?.missing || []))];
  let warnings = [...new Set(sources.flatMap(source => source.scan?.warnings || []))];
  if (roles.has('hic')) missing = missing.filter(message => !/m?cool/i.test(message));
  if (roles.has('signal')) warnings = warnings.filter(message => !message.includes('未发现 BigWig'));
  if (roles.has('gene_annotation')) warnings = warnings.filter(message => !message.includes('未发现 GTF') && !message.includes('均未发现基因注释'));
  const hicCount = usable.filter(file => file.role === 'hic').length;
  const trackCount = usable.filter(file => ['signal', 'gene_annotation', 'intervals'].includes(file.role)).length;
  const capabilities = [];
  const capabilityIds = new Set();
  for (const source of sources) {
    for (const capability of source.scan?.capabilities || []) {
      if (capabilityIds.has(capability.id)) continue;
      capabilityIds.add(capability.id);
      capabilities.push(capability);
    }
  }
  return {
    root:sources.map(source => source.scan?.root || source.path).join(' | '),
    files,
    reference:sources.find(source => source.scan?.reference?.user_annotation)?.scan.reference || sources[0]?.scan?.reference || {},
    gene:sources.find(source => source.scan?.gene)?.scan.gene || null,
    chromosomes:sources.find(source => (source.scan?.chromosomes || []).length)?.scan.chromosomes || [],
    resolutions:sources.find(source => (source.scan?.resolutions || []).length)?.scan.resolutions || [],
    capabilities,
    missing,
    warnings,
    summary:t('combinedSourceSummary', sources.length, hicCount, trackCount, usable.length),
  };
}
function saveActiveDatasetSourceView() {
  if (state.datasetSourceRestoring) return;
  const sources = includedDatasetSources();
  if (!sources.length) return;
  const selected = new Set(selectedDatasetPaths().map(datasetPathKey));
  const hasPicker = Boolean($('datasetFiles').querySelector('.dataset-file-picker'));
  for (const source of sources) {
    const sourceKeys = new Set((source.scan?.files || []).map(file => datasetPathKey(file.path)));
    if (hasPicker) source.selectedPaths = (source.scan?.files || []).filter(file => selected.has(datasetPathKey(file.path))).map(file => file.path);
    source.fileOverrides = Object.fromEntries(
      Object.entries(state.fileOverrides || {}).filter(([path]) => sourceKeys.has(datasetPathKey(path))).map(([path, value]) => [path, {...value}]),
    );
  }
  const resolution = $('datasetResolutionSelect');
  for (const source of sources) {
    if (resolution?.options?.length) source.resolution = resolution.value || 'auto';
    if ($('figureTypeSelect').value) source.figureType = $('figureTypeSelect').value;
  }
}
function renderDatasetSourceShelf() {
  const shelf = $('datasetSourceShelf');
  const list = $('datasetSourceList');
  if (!shelf || !list) return;
  shelf.hidden = state.datasetSources.length === 0;
  const includedCount = includedDatasetSources().length;
  $('datasetSourceCount').textContent = t('sourceSelectionCount', includedCount, state.datasetSources.length);
  list.replaceChildren();
  for (const source of state.datasetSources) {
    const included = source.included !== false;
    const files = (source.scan?.files || []).filter(file => file.usable);
    const hicCount = files.filter(file => file.role === 'hic').length;
    const card = document.createElement('div');
    card.className = `dataset-source-card${included ? ' included' : ''}`;

    const main = document.createElement('label'); main.className = 'dataset-source-main';
    const checkbox = document.createElement('input'); checkbox.type = 'checkbox'; checkbox.checked = included; checkbox.className = 'dataset-source-checkbox';
    checkbox.setAttribute('aria-label', `${included ? t('includedSource') : t('excludedSource')} · ${datasetSourceLabel(source)}`);
    const copy = document.createElement('span'); copy.className = 'dataset-source-copy';
    const titleRow = document.createElement('span'); titleRow.className = 'dataset-source-title-row';
    const name = document.createElement('strong'); name.textContent = datasetSourceLabel(source);
    const statePill = document.createElement('span'); statePill.className = 'dataset-source-state'; statePill.textContent = included ? t('includedSource') : t('excludedSource');
    titleRow.append(name, statePill);
    const meta = document.createElement('span'); meta.className = 'dataset-source-meta'; meta.textContent = t('sourceMeta', hicCount, files.length);
    const path = document.createElement('span'); path.className = 'dataset-source-path'; path.textContent = source.path;
    copy.append(titleRow, meta, path); main.append(checkbox, copy);
    checkbox.addEventListener('change', () => toggleDatasetSource(source.key, checkbox.checked));

    const actions = document.createElement('span'); actions.className = 'dataset-source-actions';
    const refresh = document.createElement('button');
    refresh.type = 'button'; refresh.className = 'dataset-source-refresh'; refresh.textContent = t('refreshSource');
    refresh.setAttribute('aria-label', `${t('refreshSource')} · ${datasetSourceLabel(source)}`);
    refresh.addEventListener('click', () => { void refreshDatasetSource(source.key); });
    const remove = document.createElement('button');
    remove.type = 'button'; remove.className = 'dataset-source-remove'; remove.textContent = t('removeSource');
    remove.setAttribute('aria-label', `${t('removeSource')} · ${datasetSourceLabel(source)}`);
    remove.title = state.language === 'en' ? 'Remove from this page only; files on disk are not deleted.' : '仅从当前页面移除，不会删除磁盘文件。';
    remove.addEventListener('click', () => removeDatasetSource(source.key));
    actions.append(refresh, remove);
    card.append(main, actions);
    list.appendChild(card);
  }
}
function appendDatasetNotices(scan) {
  $('datasetResults').querySelectorAll('.dataset-notices').forEach(node => node.remove());
  const notices = [...(scan?.missing || []), ...(scan?.warnings || [])];
  if (!notices.length) return;
  const note = document.createElement('small');
  note.className = 'dataset-notices';
  note.textContent = notices.join(state.language === 'en' ? '; ' : '；');
  $('datasetResults').querySelector('.dataset-results-body')?.appendChild(note);
}
function hideDatasetAuthorization() {
  const banner = $('datasetAuthorizationBanner');
  if (banner) banner.hidden = true;
}
function showDatasetAuthorization(path, detail='', failed=false) {
  const banner = $('datasetAuthorizationBanner');
  const message = $('datasetAuthorizationMessage');
  const button = $('authorizeDataset');
  if (!banner || !message || !button) return;
  message.textContent = failed ? t('authorizationFailed', detail) : t('authorizationMessage', path);
  message.title = failed ? detail : '';
  button.hidden = false;
  banner.hidden = false;
  openDialog('dataDialog');
  requestAnimationFrame(() => {
    banner.scrollIntoView({behavior:'smooth', block:'nearest'});
    button.focus({preventScroll:true});
  });
}
function renderCombinedDatasetWorkspace(focusedSource=null, fillMinimum=false) {
  const sources = includedDatasetSources();
  if (!sources.length) {
    state.datasetScan = null;
    state.contextSelectedPaths = null;
    state.fileOverrides = {};
    const results = $('datasetResults');
    results.hidden = state.datasetSources.length === 0;
    results.classList.remove('error');
    $('datasetSummary').textContent = t('noSourceSelected');
    $('datasetFiles').replaceChildren();
    $('datasetResolution').hidden = true;
    $('uploadDataset').hidden = true;
    $('buildDataset').hidden = true;
    $('addTracksDataset').hidden = true;
    hideFigureReadinessHint();
    $('workflowActionHint').hidden = true;
    updateWorkflowReadiness();
    renderDatasetSourceShelf();
      renderReferenceBuilds();
    return;
  }
  const focus = focusedSource && sources.includes(focusedSource)
    ? focusedSource
    : (activeDatasetSource() && sources.includes(activeDatasetSource()) ? activeDatasetSource() : sources[0]);
  state.datasetSourceRestoring = true;
  try {
    if (focusedSource) focusDatasetSourceFields(focus);
    state.activeDatasetKey = focus.key;
    const scan = combinedDatasetScan(sources);
    state.datasetScan = {path:focus.path, sourcePaths:sources.map(source => source.path), gene:datasetQuery(), scan};
    state.fileOverrides = Object.assign({}, ...sources.map(source => cloneFileOverrides(source.fileOverrides)));

    const results = $('datasetResults');
    results.hidden = false;
    results.classList.remove('error');
    results.querySelectorAll('.dataset-import-error,.dataset-notices').forEach(node => node.remove());
    $('datasetSummary').replaceChildren();
    const summary = document.createElement('strong'); summary.textContent = scan.summary;
    $('datasetSummary').appendChild(summary);
    $('workflowActionHint').textContent = state.language === 'en'
      ? 'Select files and describe your plot in chat, or choose a figure type above.'
      : '选好文件后，可直接在对话中描述要画的图，也可以在上方选择图类型。';
    $('workflowActionHint').hidden = false;
    const selectedPaths = sources.flatMap(source => Array.isArray(source.selectedPaths) ? source.selectedPaths : []);
    renderDatasetFiles(scan, selectedPaths, fillMinimum);
    renderReferenceBuilds();
    $('buildDataset').hidden = false;
    $('uploadDataset').hidden = false;
    appendDatasetNotices(scan);
    updateDatasetResolutionControl();
    const resolution = String(focus.resolution || 'auto');
    if ([...$('datasetResolutionSelect').options].some(option => option.value === resolution)) $('datasetResolutionSelect').value = resolution;
    const hasRealSession = Boolean(state.sessionId && !isDraftSession());
    $('applyFigureType').disabled = !hasRealSession;
    $('applyFigureType').hidden = !hasRealSession;
    $('applyFigureType').textContent = hasRealSession ? t('applyCurrent') : t('selectFigure');
  } finally {
    state.datasetSourceRestoring = false;
  }
  updateDatasetSelectionSummary();
  renderDatasetSourceShelf();
}
function displayDatasetSource(source, announce=false, fillMinimum=false) {
  if (!source) return;
  focusDatasetSourceFields(source);
  renderCombinedDatasetWorkspace(source, fillMinimum);
  if (announce && !state.activeJob) setStatus(t('sourceIncluded', datasetSourceLabel(source), includedDatasetSources().length), 'success');
}
function toggleDatasetSource(key, included) {
  saveActiveDatasetSourceView();
  const source = state.datasetSources.find(item => item.key === key);
  if (!source) return;
  source.included = included;
  const nextFocus = included ? source : (includedDatasetSources()[0] || source);
  renderCombinedDatasetWorkspace(nextFocus, false);
  if (!state.activeJob) setStatus(included ? t('sourceIncluded', datasetSourceLabel(source), includedDatasetSources().length) : t('sourceExcluded', datasetSourceLabel(source)), included ? 'success' : 'checking');
}
async function refreshDatasetSource(key) {
  const source = state.datasetSources.find(item => item.key === key);
  if (!source) return;
  saveActiveDatasetSourceView();
  focusDatasetSourceFields(source);
  await scanDatasetPath(source.path, {
    gene:datasetQuery(),
    geneInput:$('datasetGene').value.trim(),
    regionEdited:datasetRegionMode() === 'manual',
    referenceBuild:selectedReferenceBuild(),
    refresh:true,
  });
}
function clearDatasetWorkspace() {
  state.datasetScan = null;
  state.contextSelectedPaths = null;
  state.activeDatasetKey = null;
  state.fileOverrides = {};
  $('datasetResults').hidden = true;
  $('datasetResults').classList.remove('error');
  $('datasetSummary').replaceChildren();
  $('datasetFiles').replaceChildren();
  $('datasetResolution').hidden = true;
  hideDatasetAuthorization();
  $('uploadDataset').hidden = true;
  $('buildDataset').hidden = true;
  $('addTracksDataset').hidden = true;
  hideFigureReadinessHint();
  $('workflowActionHint').hidden = true;
  const hasRealSession = Boolean(state.sessionId && !isDraftSession());
  $('applyFigureType').disabled = !hasRealSession;
  $('applyFigureType').hidden = !hasRealSession;
  $('applyFigureType').textContent = hasRealSession ? t('applyCurrent') : t('selectFigure');
  updateWorkflowReadiness();
  renderDatasetSourceShelf();
  updateDatasetRegionControl();
  renderReferenceBuilds();
}
function removeDatasetSource(key) {
  saveActiveDatasetSourceView();
  const index = state.datasetSources.findIndex(source => source.key === key);
  if (index < 0) return;
  const [removed] = state.datasetSources.splice(index, 1);
  const next = includedDatasetSources()[0] || state.datasetSources[Math.min(index, state.datasetSources.length - 1)] || null;
  if (next) renderCombinedDatasetWorkspace(next, false);
  else clearDatasetWorkspace();
  if (!state.activeJob) setStatus(t('sourceRemoved', datasetSourceLabel(removed)), 'success');
}
function selectedTrackFiles() {
  const scanFiles = state.datasetScan?.scan?.files || [];
  const selected = new Set(selectedDatasetPaths().map(datasetPathKey));
  return scanFiles.filter(file => (
    file.usable
    && ['signal', 'intervals'].includes(file.role)
    && fileSupportsRole(file, file.role)
    && selected.has(datasetPathKey(file.path))
  ));
}
function newSelectedTrackFiles() {
  const existing = new Set((state.session?.spec?.data_sources || []).map(source => datasetPathKey(source.path)));
  return selectedTrackFiles().filter(file => !existing.has(datasetPathKey(file.path)));
}
function updateDatasetSelectionSummary(schedulePreview=true) {
  const picker = $('datasetFiles').querySelector('.dataset-file-picker');
  if (!picker) { hideFigureReadinessHint(); updateDatasetResolutionControl(); updateWorkflowReadiness(); updateDatasetRegionControl(); syncReferenceChoiceFromFiles(); return; }
  const item = currentFigureTypeItem();
  const rule = hicCardinality(item);
  const selectedHics = hicInputsForDataset().filter(input => input.checked);
  const selectedNames = selectedHics.map(input => input.closest('.dataset-file')?.querySelector('.dataset-file-name')?.textContent || input.dataset.datasetPath.split(/[\\/]/).pop());
  const selectedTracks = selectedTrackFiles();
  const selectedTrackNames = selectedTracks.map(file => file.name);
  updateDatasetResolutionControl();
  const sharedResolutions = selectedCommonResolutions();
  // Capability comes from the CFIZZ catalogue.  Do not infer it from the
  // word "triangle": TAD integrated views can also accept tracks, while
  // square/compartment APIs intentionally do not.
  const trackFigureSupported = item?.track_mode === 'integrated';
  const newTracks = newSelectedTrackFiles();
  const validHicCount = !rule || (selectedHics.length >= rule.min && (rule.max == null || selectedHics.length <= rule.max));
  const readiness = state.datasetScan ? workflowReadiness(item) : {ready:true, missing:'', issues:[]};
  const figureReady = readiness.ready;
  const tracksUnsupported = selectedTracks.length > 0 && !trackFigureSupported;
  const selectionMismatch = Boolean(rule && !validHicCount);
  const regionError = datasetRegionError();
  const actionBusy = state.datasetActionInFlight || Boolean(state.activeJob);
  renderPairing();
  // A track selection must never prevent the selected Hi-C figure from being
  // built. Unsupported tracks remain available for an integrated workflow.
  const canBuildFigure = selectedHics.length > 0 && validHicCount && figureReady && !regionError;
  const comparisonHint = selectedHics.length >= 2 && rule?.max === 1
    ? (state.language === 'en'
      ? 'Tip: choose “Two-sample Hi-C comparison” to use both.'
      : '提示：要对比两个样本，请选择“双样本 Hi-C 对比”。')
    : '';
  const count = picker.querySelector('.dataset-selection-count');
  if (count) {
    count.replaceChildren();
    const header = document.createElement('div'); header.className = 'selection-summary-header';
    const headerCopy = document.createElement('div');
    const title = document.createElement('strong'); title.textContent = state.language === 'en' ? 'Current figure inputs' : '当前绘图输入';
    const requirement = document.createElement('small');
    requirement.textContent = `${item?.label || $('figureTypeSelect').value} · ${state.language === 'en' ? 'Requires' : '需要'} ${figureRequirementText(item)}`;
    headerCopy.append(title, requirement);
    const status = document.createElement('span'); status.className = `selection-status ${canBuildFigure ? 'ready' : 'pending'}`;
    status.textContent = canBuildFigure
      ? (state.language === 'en' ? 'Ready' : '可以生成')
      : regionError || readinessStatusText(readiness, selectionMismatch);
    header.append(headerCopy, status); count.appendChild(header);

    const metrics = document.createElement('div'); metrics.className = 'selection-metrics';
    const addMetric = (labelText, valueText, tone='') => {
      const metric = document.createElement('div'); metric.className = `selection-metric${tone ? ` ${tone}` : ''}`;
      const label = document.createElement('span'); label.textContent = labelText;
      const value = document.createElement('strong'); value.textContent = valueText;
      metric.append(label, value); metrics.appendChild(metric);
    };
    addMetric('Hi-C', selectedNames.length
      ? `${selectedNames.length} · ${selectedNames.join(state.language === 'en' ? ', ' : '、')}`
      : (state.language === 'en' ? 'Not selected' : '尚未选择'), selectedNames.length ? 'has-value' : 'empty');
    addMetric(state.language === 'en' ? 'Resolution' : '共同分辨率', sharedResolutions?.length
      ? sharedResolutions.map(value => `${formatBp(value)} bp`).join(state.language === 'en' ? ', ' : '、')
      : sharedResolutions === null ? (state.language === 'en' ? 'Server validation' : '服务端校验') : (state.language === 'en' ? 'None' : '无'), sharedResolutions?.length ? 'has-value' : 'empty');
    addMetric(state.language === 'en' ? 'Tracks' : '附加轨道', selectedTrackNames.length
      ? `${selectedTrackNames.length} · ${selectedTrackNames.join(state.language === 'en' ? ', ' : '、')}`
      : (state.language === 'en' ? 'None' : '无'), selectedTrackNames.length ? 'has-value' : 'empty');
    count.appendChild(metrics);
    if (comparisonHint) {
      const tip = document.createElement('p'); tip.className = 'selection-tip'; tip.textContent = comparisonHint; count.appendChild(tip);
    }
  }
  const toolbarTitle = picker.querySelector('.dataset-file-toolbar-title');
  if (toolbarTitle) {
    const selectedCount = selectedDatasetPaths().length;
    const fileCount = Number(picker.dataset.fileCount || 0);
    toolbarTitle.textContent = state.language === 'en'
      ? `Detected files · ${selectedCount}/${fileCount} selected`
      : `检测到的文件 · 已选 ${selectedCount}/${fileCount}`;
  }
  picker.querySelectorAll('.dataset-file').forEach(row => {
    row.classList.toggle('selected', Boolean(row.querySelector('input[data-dataset-path]')?.checked));
  });
  updateFigureReadinessHint(readiness, selectionMismatch, rule);
  $('buildDataset').disabled = actionBusy || !canBuildFigure;
  $('addTracksDataset').hidden = !state.sessionId || isDraftSession() || !selectedTracks.length || !trackFigureSupported;
  $('addTracksDataset').disabled = actionBusy || !newTracks.length || !trackFigureSupported;
  $('addTracksDataset').textContent = newTracks.length
    ? (state.language === 'en' ? `Add ${newTracks.length} new track${newTracks.length === 1 ? '' : 's'} to current figure` : `添加 ${newTracks.length} 条新轨道到当前图`)
    : t('trackAlreadyPresent');
  $('buildDataset').textContent = actionBusy
      ? (state.language === 'en' ? 'Preparing figure…' : '正在准备图形…')
      : canBuildFigure
      ? (state.language === 'en'
        ? `Build “${item?.label || 'figure'}”${tracksUnsupported ? ` ${t('tracksExcluded')}` : ''}`
        : `生成「${item?.label || '所选图形'}」${tracksUnsupported ? t('tracksExcluded') : ''}`)
      : regionError
        ? t('specifyRegion')
      : selectionMismatch
        ? (state.language === 'en' ? `Adjust Hi-C selection (${cardinalityText(rule)})` : `调整 Hi-C 选择（${cardinalityText(rule)}）`)
        : (state.language === 'en' ? `Missing: ${readiness.missing || 'required input'}` : `缺少：${readiness.missing || '所需输入'}`);
  $('buildDataset').title = actionBusy
    ? (state.language === 'en' ? 'The current request is still running.' : '当前请求仍在处理中，请勿重复提交。')
    : canBuildFigure ? '' : (regionError
    ? regionError
    : selectionMismatch
    ? (state.language === 'en' ? `Select ${cardinalityText(rule)}.` : `请选择${cardinalityText(rule)}。`)
    : (state.language === 'en' ? `Missing: ${readiness.missing}` : `缺少：${readiness.missing}`));
  if (tracksUnsupported) {
    $('workflowActionHint').textContent = state.language === 'en'
      ? `${item?.label || 'This figure'} uses a CFIZZ API without an integrated track panel. The Hi-C figure can still be built; switch to an integrated CFIZZ workflow to place the checked tracks below it.`
      : `${item?.label || '当前图形'} 使用的 CFIZZ 官方接口没有整合轨道面板。仍可生成 Hi-C 图；如需把已选轨道放在图下方，请切换到支持整合轨道的 CFIZZ 工作流。`;
    $('workflowActionHint').hidden = false;
  }
  updateWorkflowReadiness();
  saveActiveDatasetSourceView();
  syncReferenceChoiceFromFiles();
  if (schedulePreview) scheduleDatasetRegionPreview();
}
function renderDatasetFiles(scan, selectedPaths=null, fillMinimum=false) {
  const target = $('datasetFiles');
  target.replaceChildren();
  const files = scan.files.filter(item => item.usable);
  const selectedKeys = Array.isArray(selectedPaths) ? new Set(selectedPaths.map(datasetPathKey)) : null;
  if (!files.length) {
    target.textContent = state.language === 'en' ? 'No supported files were found.' : '没有发现可选择的支持文件。';
    return;
  }
  const picker = document.createElement('div');
  picker.className = 'dataset-file-picker';
  picker.dataset.fileCount = String(files.length);
  const heading = document.createElement('div');
  heading.className = 'dataset-selection-count';
  picker.appendChild(heading);
  const fileSection = document.createElement('details');
  fileSection.className = 'dataset-files-section';
  const toolbar = document.createElement('summary');
  toolbar.className = 'dataset-file-toolbar';
  const toolbarRow = document.createElement('span');
  toolbarRow.className = 'dataset-file-toolbar-row';
  const toolbarTitle = document.createElement('strong');
  toolbarTitle.className = 'dataset-file-toolbar-title';
  const toolbarActions = document.createElement('span');
  toolbarActions.className = 'dataset-file-toolbar-actions';
  const selectAll = document.createElement('button');
  selectAll.type = 'button'; selectAll.textContent = t('selectAll');
  const clearAll = document.createElement('button');
  clearAll.type = 'button'; clearAll.textContent = t('clearAll');
  const setAll = (checked, event) => {
    event.preventDefault();
    event.stopPropagation();
    picker.querySelectorAll('input[data-dataset-path]:not(:disabled)').forEach(input => { input.checked = checked; });
    enforceDatasetSelectionForFigure(null, false);
  };
  selectAll.addEventListener('click', event => setAll(true, event));
  clearAll.addEventListener('click', event => setAll(false, event));
  toolbarActions.append(selectAll, clearAll);
  toolbarRow.append(toolbarTitle, toolbarActions);
  toolbar.appendChild(toolbarRow);
  const fileList = document.createElement('div');
  fileList.className = 'dataset-file-list';
  fileSection.append(toolbar, fileList);
  picker.appendChild(fileSection);
  const showSourceGroups = new Set(files.map(file => file.dataset_source_key).filter(Boolean)).size > 1;
  let previousSourceKey = null;
  for (const file of files) {
    if (showSourceGroups && file.dataset_source_key !== previousSourceKey) {
      const sourceHeading = document.createElement('div'); sourceHeading.className = 'dataset-file-source-heading';
      const sourceName = document.createElement('strong'); sourceName.textContent = file.dataset_source_label || (state.language === 'en' ? 'Data source' : '数据源');
      const sourceHint = document.createElement('span'); sourceHint.textContent = state.language === 'en' ? 'Imported source' : '导入来源';
      sourceHeading.append(sourceName, sourceHint); fileList.appendChild(sourceHeading);
      previousSourceKey = file.dataset_source_key;
    }
    const row = document.createElement('div');
    row.className = `dataset-file${file.role === 'unknown' ? ' unknown' : ''}`;
    row.title = `${file.path}\n${(file.role_evidence || []).join('；')}`;
    const label = document.createElement('label'); label.className = 'dataset-file-select';
    const input = document.createElement('input');
    input.type = 'checkbox'; input.checked = selectedKeys ? selectedKeys.has(datasetPathKey(file.path)) : false; input.dataset.datasetPath = file.path;
    const compatibleRoles = compatibleRolesForFile(file);
    const sourceCompatible = fileSupportsRole(file, file.role);
    input.disabled = file.role === 'unknown' || !sourceCompatible || !compatibleRoles.length;
    if (input.disabled) input.checked = false;
    input.addEventListener('change', () => {
      if (file.role === 'gene_annotation' && input.checked) {
        for (const other of document.querySelectorAll('#datasetFiles input[data-dataset-path]')) {
          if (other !== input && datasetFileByPath(other.dataset.datasetPath)?.role === 'gene_annotation') other.checked = false;
        }
      }
      enforceDatasetSelectionForFigure(input, false);
    });
    const name = document.createElement('span'); name.className = 'dataset-file-name'; name.textContent = file.name;
    label.append(input, name); row.appendChild(label);
    const resolutionMeta = file.role === 'hic' && Array.isArray(file.resolutions) && file.resolutions.length
      ? ` · ${file.resolutions.map(value => formatBp(Number(value))).join('/')}`
      : '';
    const controls = document.createElement('div'); controls.className = 'dataset-file-controls';
    const allowedRoles = compatibleRoles;
    const roleSelect = document.createElement('select'); roleSelect.className = 'dataset-role-select'; roleSelect.title = t('detectedRole'); roleSelect.setAttribute('aria-label', `${t('detectedRole')} · ${file.name}`);
    if (!allowedRoles.length) {
      const option = document.createElement('option'); option.value = 'unknown'; option.textContent = state.language === 'en' ? 'Unrecognized' : '未识别'; roleSelect.appendChild(option); roleSelect.disabled = true;
    } else {
      for (const role of allowedRoles) {
        const option = document.createElement('option'); option.value = role; option.textContent = datasetRoleLabel(role); roleSelect.appendChild(option);
      }
      roleSelect.value = allowedRoles.includes(file.role) ? file.role : allowedRoles[0];
      roleSelect.disabled = allowedRoles.length < 2;
    }
    const sampleInput = document.createElement('input'); sampleInput.type = 'text'; sampleInput.className = 'dataset-sample-input'; sampleInput.maxLength = 120; sampleInput.placeholder = t('sampleName'); sampleInput.value = file.sample || file.auto_sample || ''; sampleInput.disabled = file.role === 'unknown'; sampleInput.setAttribute('aria-label', `${t('sampleName')} · ${file.name}`);
    controls.append(sampleInput, roleSelect); row.appendChild(controls);
    const confidence = Math.round(Number(file.role_confidence ?? 0) * 100);
    const meta = document.createElement('small'); meta.className = 'dataset-file-meta';
    const updateMeta = () => {
      const incompatibleHint = !sourceCompatible
        ? (state.language === 'en' ? ' · incompatible source format' : ' · 数据格式与该角色不兼容')
        : '';
      meta.textContent = `${datasetRoleLabel(file.role)}${file.sample ? ` · ${file.sample}` : ''}${resolutionMeta}${file.role_evidence?.length ? ` · ${confidence}%` : ''}${incompatibleHint}`;
    };
    updateMeta(); row.appendChild(meta);
    roleSelect.addEventListener('change', () => {
      file.role = roleSelect.value;
      state.fileOverrides[file.path] = {...(state.fileOverrides[file.path] || {}), role:file.role};
      updateMeta();
      enforceDatasetSelectionForFigure(input, true);
      renderReferenceBuilds();
      updateWorkflowReadiness();
      renderDatasetSourceShelf();
    });
    sampleInput.addEventListener('change', () => {
      file.sample = sampleInput.value.trim() || file.auto_sample || null;
      state.fileOverrides[file.path] = {...(state.fileOverrides[file.path] || {}), sample:file.sample || ''};
      updateMeta();
      saveActiveDatasetSourceView();
    });
    fileList.appendChild(row);
  }
  target.appendChild(picker);
  enforceDatasetSelectionForFigure(null, fillMinimum || selectedKeys === null);
}
async function scanDatasetPath(path, options={}) {
  saveActiveDatasetSourceView();
  const previousSource = activeDatasetSource();
  const inputKey = datasetPathKey(path);
  const existing = state.datasetSources.find(source => source.key === inputKey || datasetPathKey(source.path) === inputKey) || null;
  const gene = Object.prototype.hasOwnProperty.call(options, 'gene') ? options.gene : datasetQuery();
  const geneInput = options.geneInput ?? $('datasetGene').value.trim();
  const regionEdited = options.regionEdited ?? (datasetRegionMode() === 'manual');
  const referenceBuild = options.referenceBuild || selectedReferenceBuild();
  const overrides = cloneFileOverrides(existing?.fileOverrides || {});
  state.fileOverrides = cloneFileOverrides(overrides);
  state.pendingDatasetPath = path;
  state.pendingDatasetOptions = {gene, geneInput, regionEdited, referenceBuild, refresh:Boolean(options.refresh)};
  const results = $('datasetResults');
  const importButton = $('dataImportButton');
  importButton.disabled = true;
  results.hidden = false;
  results.classList.remove('error');
  hideDatasetAuthorization();
  hideFigureReadinessHint();
  $('datasetSummary').textContent = state.language === 'en' ? 'Scanning the directory and identifying file types…' : '正在扫描目录并识别数据类型……';
  $('datasetFiles').replaceChildren();
  $('datasetResolution').hidden = true;
  $('buildDataset').hidden = true;
  $('addTracksDataset').hidden = true;
  $('datasetResults').querySelectorAll('.dataset-notices').forEach(node => node.remove());
  $('buildDataset').disabled = true;
  try {
    const scan = await api('/api/datasets/scan', {
      method:'POST', body:JSON.stringify({session_id:state.sessionId, path, gene, reference_build:referenceBuild, file_overrides:overrides, refresh:Boolean(options.refresh)})
    });
    const canonicalKey = datasetPathKey(scan.root || path);
    const saved = state.datasetSources.find(source => source.key === canonicalKey) || existing;
    const refreshed = Boolean(saved || options.refresh);
    const source = saved || {};
    const previousIndex = saved ? state.datasetSources.indexOf(saved) : state.datasetSources.length;
    Object.assign(source, {
      key:canonicalKey,
      path,
      label:options.sourceLabel || saved?.label || null,
      gene,
      geneInput,
      regionEdited:Boolean(regionEdited),
      referenceBuild,
      scan,
      included:saved?.included ?? true,
      fileOverrides:cloneFileOverrides(overrides),
      selectedPaths:saved?.selectedPaths ?? null,
      resolution:saved?.resolution || 'auto',
      figureType:saved?.figureType || $('figureTypeSelect').value,
    });
    state.datasetSources = state.datasetSources.filter(item => item !== source && item.key !== canonicalKey);
    state.datasetSources.splice(Math.min(previousIndex, state.datasetSources.length), 0, source);
    state.pendingDatasetPath = null;
    state.pendingDatasetOptions = null;
    // An explicit file upload or single-file path is already a user selection.
    // A directory import remains a pool from which the user chooses inputs.
    if (!refreshed && isDraftSession() && (options.selectFiles || (
      scan.files.length === 1 && datasetPathKey(scan.files[0].path) === canonicalKey
    ))) {
      const chosen = scan.files.filter(file => file.usable && contextFileIsSelectable(file));
      state.contextSelectedPaths = [...new Set([...(state.contextSelectedPaths || []), ...chosen.map(file => file.path)])];
    }
    displayDatasetSource(source, false, !refreshed);
    updateDatasetRegionControl();
    requestAnimationFrame(() => $('datasetSourceShelf')?.scrollIntoView({block:'nearest'}));
    if (!state.activeJob) setStatus(refreshed ? t('sourceRefreshed', datasetSourceLabel(source)) : t('sourceImported', datasetSourceLabel(source)), 'success');
  } catch(error) {
    const needsAuthorization = error.message.includes('已授权目录') || /authoriz/i.test(error.message);
    if (previousSource && state.datasetSources.includes(previousSource)) {
      displayDatasetSource(previousSource, false);
      $('dataPath').value = path;
      if (needsAuthorization) {
        showDatasetAuthorization(path, error.message);
      } else {
        const note = document.createElement('div');
        note.className = 'dataset-import-error';
        note.textContent = state.language === 'en' ? `Could not import “${path}”: ${error.message}` : `未能导入“${path}”：${error.message}`;
        $('datasetResults').querySelector('.dataset-results-body')?.prepend(note);
      }
    } else {
      results.classList.add('error');
      $('datasetSummary').textContent = needsAuthorization ? t('authorizationTitle') : error.message;
      $('datasetFiles').textContent = state.language === 'en'
        ? 'Check that the directory is authorized and contains at least one .cool or .mcool file.'
        : '请确认目录已授权，并包含至少一个 .cool 或 .mcool 文件。';
      $('buildDataset').hidden = true;
      $('addTracksDataset').hidden = true;
      $('uploadDataset').hidden = true;
      if (needsAuthorization) showDatasetAuthorization(path, error.message);
    }
    if (!state.activeJob) setStatus(state.language === 'en' ? 'Data source import failed' : '数据源导入失败', 'failed');
  } finally {
    importButton.disabled = false;
  }
}
$('authorizeDataset').addEventListener('click', async () => {
  const path = state.pendingDatasetPath || $('dataPath').value.trim();
  const options = state.pendingDatasetOptions || {};
  const button = $('authorizeDataset');
  try {
    button.disabled = true;
    button.textContent = t('authorizing');
    setStatus(t('authorizing'), 'checking');
    await api('/api/datasets/authorize', {method:'POST', body:JSON.stringify({path,session_id:state.sessionId})});
    await scanDatasetPath(path, options);
  } catch(error) {
    showDatasetAuthorization(path, error.message, true);
    if (!state.activeJob) setStatus(state.language === 'en' ? 'Directory authorization failed' : '目录授权失败', 'failed');
  } finally {
    button.disabled = false;
    button.textContent = t('authorizeRetry');
  }
});
$('dismissDatasetAuthorization').addEventListener('click', () => {
  hideDatasetAuthorization();
  if (!state.activeJob) setStatus(state.language === 'en' ? 'Existing data sources remain available' : '已保留当前数据源', 'success');
});
$('figureReadinessAction').addEventListener('click', () => {
  const action = $('figureReadinessAction');
  if (action.dataset.mode === 'upload') {
    $('datasetUploadInput').click();
    return;
  }
  if (action.dataset.mode === 'resolution') {
    $('datasetResults').open = true;
    $('datasetResolution').scrollIntoView({behavior:'smooth', block:'center'});
    $('datasetResolutionSelect').focus({preventScroll:true});
    return;
  }
  const roles = new Set(String(action.dataset.roles || '').split(',').filter(Boolean));
  const inputs = [...document.querySelectorAll('#datasetFiles input[data-dataset-path]')].filter(input => {
    const file = datasetFileByPath(input.dataset.datasetPath);
    return file && (!roles.size || roles.has(file.role)) && !input.disabled;
  });
  const target = action.dataset.issue === 'too_many_role'
    ? inputs.find(input => input.checked)
    : inputs.find(input => !input.checked) || inputs[0];
  const row = target?.closest('.dataset-file') || $('datasetFiles');
  const fileSection = $('datasetFiles').querySelector('.dataset-files-section');
  $('datasetResults').open = true;
  if (fileSection) fileSection.open = true;
  requestAnimationFrame(() => {
    row.scrollIntoView({behavior:'smooth', block:'center'});
    if (target) target.focus({preventScroll:true});
    if (row.classList?.contains('dataset-file')) {
      row.classList.remove('requirement-focus');
      void row.offsetWidth;
      row.classList.add('requirement-focus');
      setTimeout(() => row.classList.remove('requirement-focus'), 1800);
    }
  });
});
$('uploadDataset').addEventListener('click', () => $('datasetUploadInput').click());
$('datasetUploadInput').addEventListener('change', async event => {
  const input = event.currentTarget;
  const files = [...(input.files || [])];
  const scanned = activeDatasetSource() || includedDatasetSources()[0] || null;
  if (!files.length || !scanned) return;
  const button = $('uploadDataset');
  try {
    button.disabled = true;
    $('workflowActionHint').textContent = t('uploading');
    $('workflowActionHint').hidden = false;
    setStatus(t('uploading'), 'checking');
    for (const file of files) {
      const response = await fetch('/api/datasets/upload', {
        method:'POST',
        headers:{'x-session-id':state.sessionId || '', 'x-filename':encodeURIComponent(file.name), 'x-target-path':encodeURIComponent(scanned.path)},
        body:file,
      });
      let payload = null;
      try { payload = await response.json(); } catch (_) { /* handled below */ }
      if (!response.ok) {
        const error = new Error(payload?.detail || `Upload failed (${response.status})`);
        error.status = response.status;
        throw error;
      }
    }
    $('workflowActionHint').textContent = t('uploadDone');
    await scanDatasetPath(scanned.path);
    const uploadedAnnotationNames = new Set(
      files.filter(file => /\.(?:gtf|gff|gff3)$/i.test(file.name)).map(file => file.name.toLowerCase())
    );
    const uploadedAnnotation = userReferenceAnnotations().find(file => uploadedAnnotationNames.has(String(file.name || '').toLowerCase()));
    if (uploadedAnnotation) {
      renderReferenceBuilds(uploadedAnnotation.path);
      applyReferenceAnnotationChoice(uploadedAnnotation.path);
    }
    setStatus(state.language === 'en' ? 'Data ready' : '数据已更新', 'success');
  } catch (error) {
    $('workflowActionHint').textContent = error.message;
    $('workflowActionHint').hidden = false;
    setStatus(state.language === 'en' ? 'Upload failed' : '补充文件上传失败', 'failed');
  } finally {
    input.value = '';
    button.disabled = false;
  }
});
$('buildDataset').addEventListener('click', async () => {
  const selected = state.datasetScan;
  if (!selected) return;
  const figureItem = currentFigureTypeItem();
  applyContextSelectionToFigure(figureItem);
  if (figureItem?.input_contract?.pairing?.requires_confirmation) {
    return startWorkflow(figureItem, contextFigureLabel(figureItem));
  }
  if (!requireValidDatasetRegion()) return;
  if (!beginDatasetAction()) return;
  try {
    $('buildDataset').disabled = true;
    const chosenPaths = selectedDatasetPaths();
    const selectedHicNames = selected.scan.files.filter(item => item.usable && item.role === 'hic' && chosenPaths.includes(item.path)).map(item => item.name);
    const rule = hicCardinality(figureItem);
    const figureReadiness = workflowReadiness(figureItem);
    if (!figureReadiness.ready) {
      throw new Error(state.language === 'en' ? `Missing data: ${figureReadiness.missing}.` : `缺少数据：${figureReadiness.missing}。请上传补充文件后重新扫描。`);
    }
    if (rule && (selectedHicNames.length < rule.min || (rule.max != null && selectedHicNames.length > rule.max))) {
      throw new Error(state.language === 'en' ? `“${figureItem.label}” requires ${cardinalityText(rule)}; ${selectedHicNames.length} selected.` : `“${figureItem.label}”需要选择${cardinalityText(rule)}；当前选择了 ${selectedHicNames.length} 个。`);
    }
    setStatus(state.language === 'en' ? 'Building selected figure' : '正在生成所选图形', 'running', workflowPreparationDetail(chosenPaths));
    const sessionId = `dataset_${Date.now()}`;
    const payload = await api('/api/sessions/from-dataset', {
      method:'POST', body:JSON.stringify({session_id:sessionId, path:selected.path, source_paths:selected.sourcePaths || [selected.path], gene:datasetQuery(), reference_build:selectedReferenceBuild(), selected_paths:chosenPaths, figure_type:$('figureTypeSelect').value || 'hic_triangle', window:500000, resolution:selectedResolutionValue(), file_overrides:fileOverridesPayload(), render:true})
    });
    state.sessionId = payload.session_id;
    updateSession(payload);
    $('chatInput').disabled = false; $('chatForm').querySelector('button').disabled = false;
    const spec = payload.spec;
    const region = `${spec.viewport.chrom}:${formatBp(spec.viewport.start)}–${formatBp(spec.viewport.end)}`;
    const scope = spec.figure_type === 'compartment_saddle'
      ? (state.language === 'en' ? 'Scope: genome-wide aggregate' : '范围：全基因组聚合')
      : (state.language === 'en' ? `Region: ${region}` : `区域：${region}`);
    const message = state.language === 'en'
      ? `Submitted: ${figureItem?.label || spec.title}\nHi-C: ${selectedHicNames.join(', ')}\n${scope}; resolution: ${formatBp(spec.analysis.resolution)} bp.${spec.metadata?.track_renderer_note ? `\n${spec.metadata.track_renderer_note}` : ''}`
      : `已提交：${figureItem?.label || spec.title}\n使用 Hi-C：${selectedHicNames.join('、')}\n${scope}；分辨率：${formatBp(spec.analysis.resolution)} bp。${spec.metadata?.track_renderer_note ? `\n${spec.metadata.track_renderer_note}` : ''}`;
    addMessage('assistant', message, 'data:directory');
    watchJob(payload.job);
  } catch(error) {
    setStatus(state.language === 'en' ? 'Figure creation failed' : '图形生成失败', 'failed');
    addMessage('assistant', error.message, 'data:directory');
  }
  finally { finishDatasetAction(); }
});
$('addTracksDataset').addEventListener('click', async () => {
  const selected = state.datasetScan;
  if (!selected || !state.sessionId || isDraftSession()) return;
  const newTracks = newSelectedTrackFiles();
  if (!newTracks.length) {
    addMessage('assistant', t('trackAlreadyPresent'), 'data:directory');
    return;
  }
  if (!beginDatasetAction()) return;
  try {
    $('addTracksDataset').disabled = true;
    setStatus(t('addingTracks'), 'running', state.language === 'en' ? 'Checking chromosome compatibility and passing the tracks to the official CFIZZ renderer…' : '正在检查染色体兼容性，并交给 CFIZZ 官方接口组织轨道……');
    const payload = await api(`/api/sessions/${state.sessionId}/tracks/from-dataset`, {
      method:'POST', body:JSON.stringify({path:selected.path, source_paths:selected.sourcePaths || [selected.path], gene:datasetQuery(), reference_build:selectedReferenceBuild(), selected_paths:selectedDatasetPaths(), file_overrides:fileOverridesPayload()})
    });
    updateSession(payload);
    const added = payload.added || {};
    const total = (added.bigwig || 0) + (added.bed || 0);
    const message = payload.already_present || !total
      ? t('trackAlreadyPresent')
      : (state.language === 'en'
        ? `Added ${added.bigwig || 0} BigWig and ${added.bed || 0} BED track${total === 1 ? '' : 's'} below the current figure.`
        : `已将 ${added.bigwig || 0} 条 BigWig 和 ${added.bed || 0} 条 BED 轨道添加到当前图下方。`);
    addMessage('assistant', `${message}${(payload.skipped_incompatible || []).length ? (state.language === 'en' ? ` ${payload.skipped_incompatible.length} incompatible file(s) were skipped.` : `另有 ${payload.skipped_incompatible.length} 个文件与当前染色体不兼容，已跳过。`) : ''}`, 'data:directory');
    if (payload.job) watchJob(payload.job);
    else if (hasCurrentPreview()) setStatus(t('completed'), 'success');
    else setStatus(t('waiting'));
  } catch(error) {
    setStatus(state.language === 'en' ? 'Track addition failed' : '轨道添加失败', 'failed');
    addMessage('assistant', error.message, 'data:directory');
  } finally {
    finishDatasetAction();
  }
});
$('chatForm').addEventListener('submit', async (event) => {
  event.preventDefault();
  const message = $('chatInput').value.trim();
  if (!message) return;
  const pairingReply = pendingPairing() && isPairingReply(message);
  if (pairingReply && (!requireValidDatasetRegion() || !beginDatasetAction())) return;
  try {
    await ensureChatSession();
    $('chatInput').value=''; addMessage('user',message);
    const workspaceContext = workspaceContextForChat();
    const datasetSelection = datasetSelectionForChat();
    let payload=await api(`/api/sessions/${state.sessionId}/chat`, {method:'POST',body:JSON.stringify({message,provider:state.provider,language:state.language,workspace_context:workspaceContext,dataset_selection:datasetSelection})});
    const usage = [payload.usage];
    if(payload.intent.requires_confirmation && !payload.job) {
      const prompt = payload.intent.action === 'workflow'
        ? (state.language === 'en' ? 'Check the files, pairings and settings. Create this figure?' : '请核对文件、样本配对和绘图参数。确认生成这张图？')
        : (state.language === 'en' ? 'This changes a scientific parameter. Continue?' : '这是科学参数修改，是否继续？');
      const accepted=window.confirm(`${payload.intent.reply}\n\n${prompt}`);
      if(accepted) payload=await api(`/api/sessions/${state.sessionId}/chat`, {method:'POST',body:JSON.stringify({message,provider:state.provider,language:state.language,workspace_context:workspaceContext,dataset_selection:datasetSelection,confirm_scientific_change:true})});
      else { addMessage('assistant',state.language === 'en' ? 'Change cancelled.' : '已取消修改。', payload.intent.planner, usage); return; }
      if (payload.usage?.used_ai) usage.push(payload.usage);
    }
    addMessage('assistant',payload.intent.reply,payload.intent.planner,usage); updateSession(payload);
    const axisEdit = payload.intent.patch?.operations?.some(op => op.field === 'style.y_scale_group');
    watchJob(payload.job, axisEdit || /y\s*[- ]?(轴|axis)|纵轴/i.test(message));
  } catch(error) { addMessage('assistant',error.message, 'system:chat'); }
  finally { if (pairingReply) finishDatasetAction(); }
});
function isPairingReply(message) {
  return /^(?:已经配对|已配对|确认配对|确认该配对|配对正确|配对无误|确认样本配对|按建议配对|confirm pairings?|already paired|pairings? confirmed)[。！.! ]*$/i.test(message);
}
$('chatInput').addEventListener('keydown', (event) => {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229) return;
  event.preventDefault();
  if (!$('chatInput').value.trim()) return;
  $('chatForm').requestSubmit();
});
async function historyAction(action) {
  try {
    const payload = await api(`/api/sessions/${state.sessionId}/${action}`, {method:'POST'});
    updateSession(payload);
    addMessage('assistant', state.language === 'en'
      ? (action === 'undo' ? 'Restored the previous version.' : 'Restored the next version.')
      : (action === 'undo' ? '已撤销到上一版。' : '已恢复下一版。'));
    watchJob(payload.job);
  } catch(error) { addMessage('assistant', error.message); }
}
$('undoButton').addEventListener('click',()=>historyAction('undo'));
$('redoButton').addEventListener('click',()=>historyAction('redo'));
async function applyFigurePreset(buttonId, englishMessage, chineseMessage) {
  if (!state.sessionId || isDraftSession()) return;
  const button = $(buttonId);
  button.disabled = true;
  try {
    const payload = await api(`/api/sessions/${state.sessionId}/chat`, {
      method:'POST', body:JSON.stringify({message:state.language === 'en' ? englishMessage : chineseMessage, provider:'local', language:state.language, render:true})
    });
    updateSession(payload);
    addMessage('assistant', payload.intent.reply, 'ui:preset');
    if (payload.job) watchJob(payload.job);
  } catch(error) { addMessage('assistant', error.message, 'ui:preset'); }
  finally { button.disabled = isDraftSession(); }
}
$('publicationPreset').addEventListener('click', () => applyFigurePreset('publicationPreset', 'publication-ready', '出版预设'));
$('comparisonPreset').addEventListener('click', () => applyFigurePreset('comparisonPreset', 'comparison preset', '比较预设'));
$('loopPreset').addEventListener('click', () => applyFigurePreset('loopPreset', 'loop preset', 'Loop 预设'));
$('openContextFileDialog').addEventListener('click', openContextFilePicker);
$('contextPickerSearch').addEventListener('input', renderContextFilePicker);
$('contextPickerRecommend').addEventListener('click', () => {
  const recommended = contextUsableFiles().filter(contextFileIsSelectable).map(file => datasetPathKey(file.path));
  state.contextDraftSelection = new Set(recommended);
  renderContextFilePicker();
});
$('contextPickerSelectVisible').addEventListener('click', () => {
  if (!state.contextDraftSelection) state.contextDraftSelection = new Set();
  document.querySelectorAll('#contextPickerList input[data-dataset-path]:not(:disabled)').forEach(input => {
    state.contextDraftSelection.add(datasetPathKey(input.dataset.datasetPath));
  });
  renderContextFilePicker();
});
$('contextPickerClear').addEventListener('click', () => { state.contextDraftSelection = new Set(); renderContextFilePicker(); });
$('applyContextFileSelection').addEventListener('click', applyContextFileSelection);
$('figureZoom').addEventListener('input', event => setFigureZoom(event.target.value));
$('fitFigure').addEventListener('click', () => setFigureZoom(100));
$('figureImage').addEventListener('load', scheduleFigureZoom);
window.addEventListener('resize', scheduleFigureZoom);
$('languageSelect').addEventListener('change', event => applyLanguage(event.target.value));
$('plannerSelect').addEventListener('change',(event)=>{ state.provider=event.target.value; updatePlannerDisplay(); });
$('apiProvider').addEventListener('change', updateApiConfigDisplay);
$('toggleApiKey').addEventListener('click', () => {
  const key = $('apiKey');
  const showing = key.type === 'text';
  key.type = showing ? 'password' : 'text';
  $('toggleApiKey').textContent = showing ? t('show') : t('hide');
});
$('apiConfigForm').addEventListener('submit', async (event) => {
  event.preventDefault();
  const provider = $('apiProvider').value;
  const apiKey = $('apiKey').value.trim();
  const model = $('apiModel').value.trim();
  if (!apiKey) { setApiConfigStatus(state.language === 'en' ? 'Enter an API Key.' : '请输入 API Key。', 'error'); return; }
  $('saveApiConfig').disabled = true;
  setApiConfigStatus(state.language === 'en' ? 'Configuring the server connection…' : '正在建立服务端连接配置……');
  try {
    const catalog = await api('/api/planners/configure', {
      method:'POST', body:JSON.stringify({provider, api_key:apiKey, model:model || null})
    });
    $('apiKey').value = '';
    $('apiKey').type = 'password';
    $('toggleApiKey').textContent = t('show');
    applyPlannerCatalog(catalog, provider);
    setApiConfigStatus(state.language === 'en' ? `${provider === 'deepseek' ? 'DeepSeek' : 'OpenAI'} enabled; subsequent messages will use this API.` : `${provider === 'deepseek' ? 'DeepSeek' : 'OpenAI'} 已启用；后续对话将使用该 API。`, 'success');
    closeDialog('apiDialog');
  } catch(error) { setApiConfigStatus(error.message, 'error'); }
  finally { $('saveApiConfig').disabled = false; }
});
$('removeApiConfig').addEventListener('click', async () => {
  const provider = $('apiProvider').value;
  try {
    const catalog = await api(`/api/planners/${provider}`, {method:'DELETE'});
    applyPlannerCatalog(catalog, 'local');
    setApiConfigStatus(state.language === 'en' ? 'API configuration cleared from server memory.' : 'API 配置已从服务端内存清除。', 'success');
  } catch(error) { setApiConfigStatus(error.message, 'error'); }
});
$('figureTypeSelect').addEventListener('change', () => { updateFigureTypeHint(); applyContextSelectionToFigure(); updateDatasetRegionControl(); });
$('datasetResolutionSelect').addEventListener('change', updateDatasetSelectionSummary);
$('datasetRegionMode').addEventListener('change', () => {
  updateDatasetRegionControl();
  if (datasetRegionMode() === 'manual') $('datasetGene').focus();
  if (state.datasetScan) updateDatasetSelectionSummary();
});
$('datasetGene').addEventListener('input', () => {
  state.regionEdited = datasetRegionMode() === 'manual';
  updateDatasetRegionControl();
  if (state.datasetScan) updateDatasetSelectionSummary();
});
$('referenceBuild').addEventListener('change', () => {
  applyReferenceAnnotationChoice(selectedReferenceAnnotationPath());
  scheduleDatasetRegionPreview(100);
});
$('applyFigureType').addEventListener('click', async () => {
  const figureType = $('figureTypeSelect').value;
  const item = state.figureTypes.find(value => value.id === figureType);
  if (state.datasetScan && item && (item.input_contract?.pairing?.requires_confirmation || (state.sessionId && !isDraftSession()))) {
    const contextPaths = contextSelectedDatasetPaths();
    const workflowPaths = projectedDatasetPathsForFigure(item, contextPaths, contextPaths);
    await startWorkflow(item, item.label, workflowPaths);
    return;
  }
  if ((!state.sessionId || isDraftSession()) && state.datasetScan) {
    applyContextSelectionToFigure(item);
    if (!requireValidDatasetRegion()) return;
    if (!beginDatasetAction()) return;
    try {
      setStatus(state.language === 'en' ? 'Building selected figure' : '正在生成所选图形', 'running', workflowPreparationDetail(selectedDatasetPaths()));
      const sessionId = `dataset_${Date.now()}`;
      const payload = await api('/api/sessions/from-dataset', {
        method:'POST', body:JSON.stringify({session_id:sessionId, path:state.datasetScan.path, source_paths:state.datasetScan.sourcePaths || [state.datasetScan.path], gene:datasetQuery(), reference_build:selectedReferenceBuild(), selected_paths:selectedDatasetPaths(), figure_type:figureType, window:500000, resolution:selectedResolutionValue(), file_overrides:fileOverridesPayload(), render:true})
      });
      state.sessionId = payload.session_id;
      updateSession(payload);
      $('chatInput').disabled = false;
      $('chatForm').querySelector('button').disabled = false;
      const chosen = new Set(selectedDatasetPaths());
      const hicNames = state.datasetScan.scan.files.filter(file => file.usable && file.role === 'hic' && chosen.has(file.path)).map(file => file.name);
      addMessage('assistant', state.language === 'en'
        ? `Submitted: ${item?.label || figureType}\nHi-C: ${hicNames.join(', ')}`
        : `已提交：${item?.label || figureType}\n使用 Hi-C：${hicNames.join('、')}`, 'data:directory');
      watchJob(payload.job);
    } catch (error) {
      setStatus(state.language === 'en' ? 'Figure creation failed' : '图形生成失败', 'failed');
      addMessage('assistant', error.message, 'data:directory');
    } finally {
      finishDatasetAction();
    }
    return;
  }
  if (!state.sessionId) return;
  if (!beginDatasetAction()) return;
  try {
    const payload = await api(`/api/sessions/${state.sessionId}/patch`, {
      method:'POST', body:JSON.stringify({patch:{summary:`切换图类型为 ${item.label}`,operations:[
        {op:'update',target_kind:'figure',field:'figure_type',value:figureType},
        {op:'update',target_kind:'figure',field:'workflow_source_ids',value:[]},
        {op:'update',target_kind:'figure',field:'workflow_options',value:{}}
      ]},render:true})
    });
    addMessage('assistant', figureType === 'compartment_saddle'
      ? (state.language === 'en'
          ? `Switched to ${item.label}. This is a genome-wide aggregate; the E1 grid will be used automatically.`
          : `已切换为${item.label}。这是全基因组聚合分析，将自动采用 E1 文件的分辨率。`)
      : (state.language === 'en'
          ? `Switched to ${item.label}; region, resolution, and data sources are unchanged.`
          : `已切换为${item.label}，区域、分辨率和数据源保持不变。`));
    updateSession(payload); watchJob(payload.job);
  } catch(error) { addMessage('assistant', error.message); }
  finally { finishDatasetAction(); }
});
applyLanguage(state.language);
applyFigureZoom();
checkServerCompatibility();
loadPlannerStatus();
loadReferenceBuilds();
loadFigureTypes();
initializeChatSession();
