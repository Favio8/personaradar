export interface PageResult<T> {
  items: T[]
  total: number
  page: number
  page_size: number
}

export interface PushConfig {
  night_silence?: {
    enabled?: boolean
    start?: string
    end?: string
  }
  min_interval_minutes?: number
  push_mode?: 'group' | 'direct'
  news_push_mode?: 'group' | 'direct'
  realtime_enabled?: boolean
}

export interface DirectionConfig {
  template_id?: string
  keywords?: string[]
  arxiv_categories?: string[]
  sources?: {
    semantic_scholar?: boolean
    pubmed?: boolean
  }
  tracks?: string[]
}

export interface DirectionTemplate {
  template_id: string
  label: string
  description: string
  keywords: string[]
  arxiv_categories: string[]
  sources: { semantic_scholar?: boolean; pubmed?: boolean }
  tracks: string[]
}

export interface Chat {
  id: number
  chat_id: string
  chat_name: string | null
  tenant_key: string | null
  enabled: boolean
  timezone: string
  push_time: string
  news_enabled?: boolean
  news_push_time?: string
  push_config?: PushConfig | null
  direction_config?: DirectionConfig | null
  created_at: string
  updated_at: string
}

export interface NewsFeed {
  id: number
  name: string
  url: string
  homepage: string | null
  source_kind: string
  enabled: boolean
  last_error: string | null
  last_fetched_at: string | null
  last_success_at?: string | null
  next_fetch_at?: string | null
  fetch_failures?: number
  recent_grouped_items?: number
  etag?: string | null
  created_at: string
  updated_at: string
}

export interface ProfileTopic {
  name: string
  weight: number
  expires_at?: string
}

export interface ProfileData {
  explicit?: { directions?: ProfileTopic[]; negative_topics?: ProfileTopic[] }
  inferred?: { directions?: ProfileTopic[]; negative_topics?: ProfileTopic[] }
  temporary?: { directions?: ProfileTopic[] }
}

export interface ProfileEventItem {
  id: number
  member_profile_id: number
  event_type: string
  payload: Record<string, unknown> | null
  created_at: string
}

export interface MemberFeedback {
  id: number
  member_profile_id: number
  paper_id: number
  action: string
  source_job_id: string | null
  card_message_id: string | null
  payload: Record<string, unknown> | null
  created_at: string
  member_name?: string | null
  member_open_id?: string
  paper_title?: string
  paper_source?: string
  paper_external_id?: string
}

export type AcademicProfileState = 'confirmed' | 'generating' | 'failed' | 'draft' | 'none' | 'unbound'

export interface MemberAcademicStatus {
  state: AcademicProfileState
  direction_id?: number
  direction_name?: string
  version_no?: number
  confirmed_at?: string
  generation_error?: string | null
  draft_status?: string
}

export interface MemberAcademicPaper {
  title?: string | null
  authors?: string[]
  year?: number | null
  doi?: string | null
  arxiv?: string | null
  url?: string | null
  parse_status?: string
  verified?: boolean
}

export interface MemberAcademicTask {
  id: string
  status: string
  phase: string
  error_code?: string | null
  error_message?: string | null
  created_at: string
  finished_at?: string | null
}

export interface MemberAcademicDirection {
  id: number
  name: string
  description?: string
  relation_type?: string | null
  is_active_primary: boolean
  state: string
  draft_status: string
  draft_revision: number
  generation_error?: string | null
  updated_at: string
  active_version?: {
    version_no: number
    relation_type: string
    confirmed_at?: string | null
    structured?: Record<string, unknown>
    excluded_topics?: string[]
    papers?: MemberAcademicPaper[]
  } | null
  draft: { paper_count: number; papers?: MemberAcademicPaper[]; generation_error?: string | null }
  tasks: MemberAcademicTask[]
}

export interface MemberAcademicProfile {
  member_profile_id: number
  chat_id: string
  chat_name?: string | null
  member_name?: string | null
  legacy_research_direction?: string
  keywords?: string[]
  negative_keywords?: string[]
  profile_enabled?: boolean
  account: { id: number; username: string; display_name?: string | null; enabled: boolean; last_login_at?: string | null } | null
  state?: AcademicProfileState
  status: MemberAcademicStatus
  directions: MemberAcademicDirection[]
  archived_count: number
}

export interface Member {
  id: number
  chat_id: string
  chat_name?: string | null
  chats?: Array<{ chat_id: string; chat_name: string | null }>
  open_id: string
  user_id: string | null
  name: string | null
  research_direction: string
  keywords: string[]
  negative_keywords: string[]
  profile_data?: ProfileData | null
  enabled: boolean
  created_at: string
  updated_at: string
  last_recommended_at: string | null
  recent_recommendation_count: number
  academic_profile?: MemberAcademicStatus
}

export interface Paper {
  id: number
  source: string
  external_id: string
  title: string
  abstract: string
  authors: string[]
  url: string
  pdf_url: string | null
  doi?: string | null
  categories: string[]
  published_at: string
  created_at: string
  summary_zh?: string | null
  summary?: Record<string, unknown> | null
  matches?: Match[]
  pushes?: PushLog[]
}

export interface Match {
  id: number
  paper_id: number
  member_profile_id: number
  score: number
  reason: string
  matched_keywords: string[]
  match_type?: string
  paper_title: string
  member_name: string | null
  member_open_id: string
  created_at: string
}

export interface SupervisorOverview {
  new_papers: number
  recommended: number
  interactions: number
  interaction_rate: number
  chat_count?: number
  scope?: 'chat' | 'all'
  comment_count?: number
}

export interface ChatFleetSummary {
  id: number
  chat_id: string
  chat_name: string | null
  enabled: boolean
  template_id: string | null
  direction_keywords: string[]
  member_count: number
  push_time: string
  last_digest_at: string | null
  last_digest_date: string | null
  last_eligible_members: number | null
  last_covered_members: number | null
  last_coverage_rate: number | null
  last_job_id: string | null
}

export interface CoverageMatrix {
  members: string[]
  topics: string[]
  matrix: number[][]
}

export interface DirectionGap {
  direction: string
  paper_count_7d: number
  severity: string
}

export interface SeminarPick {
  paper_id: number
  title: string
  url?: string
  members: string[]
  member_count: number
}

export interface WeeklyCommentGroup {
  paper_id: number
  title: string
  url: string
  comments: Array<{
    member_name: string
    content: string
    sentiment: string | null
    created_at: string | null
  }>
}

export interface WeeklyReportData {
  summary: SupervisorOverview
  cross_topics: SeminarPick[]
  gaps: DirectionGap[]
  seminar_picks: SeminarPick[]
  comments?: WeeklyCommentGroup[]
  generated_at?: string
}

export interface WeeklyReportPayload {
  chat_id: string
  week_start: string
  week_end: string
  report_data: WeeklyReportData
}

export interface WeeklyReportListItem {
  id: number
  chat_id: string
  chat_name?: string | null
  week_start: string
  week_end: string
  pushed_at: string | null
  created_at: string | null
  report_data: WeeklyReportData
}

export interface WeeklyReportMultiPayload {
  scope: 'all'
  reports: WeeklyReportPayload[]
  sections: Array<{
    chat_id: string
    chat_name: string
    week_start: string
    week_end: string
    summary: SupervisorOverview
    seminar_picks: SeminarPick[]
  }>
  chat_count: number
}

export interface Job {
  id: string
  kind: string
  status: string
  chat_id: string | null
  celery_task_id: string | null
  progress: number
  parameters: Record<string, unknown>
  result: Record<string, unknown>
  error: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
  scheduled_for: string | null
}

export interface PushLog {
  id: number
  chat_id: string
  paper_id: number
  paper_title: string
  job_id: string | null
  message_id: string | null
  status: string
  channel: 'digest' | 'realtime' | string
  error: string | null
  pushed_at: string | null
  created_at: string
}

export interface MemberRecommendation {
  id: number
  job_id: string | null
  chat_id: string
  member_profile_id: number
  member_name: string | null
  member_open_id: string
  paper_id: number
  paper_title: string
  score: number
  reason: string
  rank: number
  status: string
  recommended_at: string
  pushed_at: string | null
}

export interface CommandLog {
  id: number
  message_id: string
  chat_id: string
  open_id: string
  command: string
  raw_message: string
  response: string | null
  status: string
  created_at: string
}

export interface AuditLog {
  id: number
  actor: string
  action: string
  resource_type: string
  resource_id: string | null
  before_data: Record<string, unknown>
  after_data: Record<string, unknown>
  ip_address: string | null
  created_at: string
}

export interface DigestMetricPoint {
  digest_date: string
  job_id: string
  eligible_members: number
  covered_members: number
  coverage_rate: number
  explore_impressions: number
  explore_clicks: number
  explore_interaction_rate: number
  llm_total: number
  llm_failures: number
  llm_failure_rate: number
}

export interface AlertRecord {
  id: number
  kind: 'coverage_drop' | 'llm_failure_spike'
  severity: 'warning' | 'critical'
  digest_date: string
  chat_id: string | null
  metric_value: number
  threshold: number
  message: string
  notified: boolean
  resolved_at: string | null
  created_at: string | null
}

export interface AlertListResponse {
  items: AlertRecord[]
  total: number
}

export interface DashboardData {
  counts: Record<string, number>
  today: Record<string, number>
  job_statuses: Record<string, number>
  push_statuses: Record<string, number>
  member_coverage: {
    eligible: number
    covered: number
    no_match: number
    failed: number
    rate: number
  }
  job_trend: Array<{ date: string; count: number }>
  recent_jobs: Job[]
  recent_commands: CommandLog[]
}

export interface SystemStatus {
  checked_at: string
  services: Array<{
    key: string
    name: string
    status: string
    detail: string
    last_seen?: string | null
  }>
}

export interface PortalChatInfo {
  chat_id: string
  chat_name: string | null
  member_profile_id: number
  enabled: boolean
}

export interface PortalMe {
  single_user_mode?: boolean
  username: string
  display_name: string | null
  open_id: string
  last_login_at: string | null
  chats: PortalChatInfo[]
}

export interface PortalOverview {
  username: string
  chats: PortalChatInfo[]
  stats: {
    total_recommendations: number
    pushed: number
    by_channel: Record<string, number>
    by_status: Record<string, number>
    by_chat: Array<{ chat_id: string; chat_name: string | null; total: number }>
    feedback_counts: Record<string, number>
    feedback_rate: number
    news_pushed: number
  }
  interests: Array<{
    chat_id: string
    chat_name: string | null
    member_profile_id: number
    research_direction: string
    keywords: string[]
    inferred_topics: string[]
    temporary_topics: string[]
  }>
}

export interface MemberNewsFeedOption {
  id: number
  name: string
  url: string
  homepage: string | null
  source_kind: string
  enabled: boolean
  feed_enabled: boolean
  is_default: boolean
  is_member_added: boolean
  customized: boolean
}

export interface MemberNewsFeedsResponse {
  customized: boolean
  items: MemberNewsFeedOption[]
}

export interface PortalNewsItem {
  id: number
  chat_id: string
  chat_name: string | null
  pushed_at: string | null
  score: number | null
  reason: string | null
  qualification_recorded?: boolean
  matched_keywords: string[]
  news: {
    id: number
    title: string
    summary: string
    summary_zh: string
    url: string
    original_url?: string | null
    provider?: string
    withdrawn?: boolean
    correction_pending?: boolean
    alternate_sources?: { id: number; title: string; url: string; original_url?: string; provider?: string; source_name: string }[]
    author: string
    published_at: string | null
    submitted_at?: string | null
    original_year?: number | null
    source_name: string
    source_kind: string
  }
}

export interface RadarScanPlan {
  goal: string
  queries: string[]
  sources: string[]
  lookback_days: number
  rationale: string
  model: string
  input_version?: string | null
  executed_sources?: string[]
  search_steps?: {
    stage: 'initial' | 'followup'
    action: 'search' | 'lookup_reference' | 'stop'
    source?: string
    query?: string
    received?: number
    admitted?: number
    reason?: string
    failed?: boolean
    outcome?: string
    strategy?: 'planned_query'
  }[]
}

export interface PaperDecisionEvidence {
  source_id: string
  page: number | null
  locator: string
  observed: string
}

export interface PaperDecisionBody {
  schema_version: number
  tier: 'must_read' | 'daily_digest' | 'discard'
  raw_relevance: number
  summary_zh: string
  core_method: string
  key_results: string[]
  must_read_reason: string
  topic_fit: string[]
  evidence: PaperDecisionEvidence[]
  critic_passed: boolean
  critic_reason: string
}

export interface PaperDecisionSnapshot {
  document_id?: string | null
  schema_version: number
  policy_version: string
  input_version: string
  text_model: string
  vision_model: string | null
  critic_model: string | null
  proposed_tier: string | null
  downgrade_reason: string | null
  vision_retryable?: boolean
  deliverable: boolean
  gate_reasons: string[]
  visual_review?: {
    stage: 'overview' | 'followup' | 'inspect'
    pages: number[]
    model?: string | null
    action?: 'inspect_page' | 'stop'
    target_page?: number
    outcome?: 'confirmed' | 'insufficient' | 'invalid_page' | 'unavailable' | 'failed'
    reason?: string
  }[]
  decision: PaperDecisionBody
}

export interface PortalRecommendation {
  read_at?: string | null
  decision?: PaperDecisionSnapshot | null
  content_lane?: string
  review_id?: string | null
  direction_evidence?: RecommendationDirectionEvidence[]
  id: number
  chat_id: string
  chat_name: string | null
  channel: string
  status: string
  score: number
  reason: string
  rank: number
  recommended_at: string
  pushed_at: string | null
  feedback_actions: string[]
  comment_count: number
  paper: {
    id: number
    source: string
    title: string
    abstract: string
    summary_zh: string | null
    contributions?: string[]
    keywords?: string[]
    authors: string[]
    url: string
    pdf_url: string | null
    categories: string[]
    published_at: string
    venue: string
  }
}

export interface PaperComment {
  id: number
  member_name: string
  chat_name: string | null
  content: string
  sentiment: 'positive' | 'negative' | 'neutral' | null
  analysis_status: string
  created_at: string
}

export interface CommentHistoryItem {
  id: number
  member_name: string
  chat_name: string | null
  paper_id: number
  paper_title: string
  paper_url: string
  content: string
  sentiment: 'positive' | 'negative' | 'neutral' | null
  analysis_status: string
  created_at: string
}

export interface AdminComment extends CommentHistoryItem {
  member_open_id: string
  chat_id: string
  topics: string[]
}

export interface PortalProfile {
  member_profile_id: number
  chat_id: string
  chat_name: string | null
  enabled: boolean
  research_direction: string
  keywords: string[]
  negative_keywords: string[]
}

export interface PortalFollow {
  follow_id: number
  entity_id: number
  kind: 'author' | 'venue' | 'source'
  display_name: string
  canonical_key: string
  aliases: string[]
  metadata: Record<string, unknown>
  enabled: boolean
  weight: number
  name_only: boolean
  feed_id: number | null
}

export interface PortalProfileBundle {
  profile: {
    member_profile_id: number
    open_id: string
    display_name: string | null
    research_direction: string
    keywords: string[]
    negative_keywords: string[]
    enabled: boolean
    classic_enabled?: boolean
    classic_available?: boolean
    updated_at: string
    has_confirmed_directions: boolean
  } | null
  chats: PortalChatInfo[]
  follows: {
    authors: PortalFollow[]
    venues: PortalFollow[]
    sources: PortalFollow[]
  }
  follows_enabled: boolean
  paper_sources: {
    openalex?: boolean
    openalex_available?: boolean
    arxiv: boolean
    semantic_scholar: boolean
    pubmed: boolean
    customized: boolean
    editable: boolean
  }
}

export interface PortalFollowMatch {
  paper_id: number
  title: string
  url: string
  pdf_url: string | null
  authors: string[]
  venue: string | null
  published_at: string
  summary_zh: string | null
  matched_follows: Array<{
    kind: 'author' | 'venue'
    key: string
    display_name: string
  }>
}

export interface PortalFollowSubmission {
  id: number
  chat_id: string
  chat_name: string | null
  entity_id: number
  kind: 'author' | 'venue' | 'source'
  display_name: string
  canonical_key: string
  requested_by_open_id: string
  status: 'pending' | 'approved' | 'rejected'
  reason: string | null
  review_note: string | null
  reviewed_at: string | null
  created_at: string
}

export interface FollowStats {
  days: number
  follows_by_kind: Record<string, number>
  submissions_by_status: Record<string, number>
  group_bindings: number
  follow_matches: number
  follow_feedback: Record<string, number>
  removed_follows: number
  follow_hit_rate: number
  follow_feedback_rate: number
  follow_unfollow_rate: number
}

export interface GroupFollowBinding {
  id: number
  chat_id: string
  chat_name: string | null
  entity_id: number
  kind: 'author' | 'venue' | 'source'
  display_name: string
  canonical_key: string
  approved_at: string
}

export interface MemberAccount {
  id: number
  username: string
  open_id: string
  display_name: string | null
  member_name: string | null
  chats: PortalChatInfo[]
  enabled: boolean
  last_login_at: string | null
  created_at: string | null
}

export interface MemberAccountPerson {
  open_id: string
  name: string | null
  chats: PortalChatInfo[]
  bound_username: string | null
}

export interface MemberAccountBulkResult {
  created: number
  failed: number
  results: { username: string; status: string; detail?: string }[]
}

export type DirectionState =
  | 'draft'
  | 'generating'
  | 'ready'
  | 'failed'
  | 'confirmed'
  | 'confirmed_with_draft'
  | 'archived'

export interface DirectionLimits {
  max_directions: number
  name_min: number
  name_max: number
  description_min: number
  description_max: number
  confirm_min_papers: number
  confirm_max_papers: number
  max_excluded_topics: number
  max_excluded_topic_chars: number
  max_upload_mb: number
  daily_generation_limit: number
}

export interface DirectionPaperCandidate {
  title?: string
  authors?: string[]
  year?: number | null
  doi?: string | null
  arxiv?: string | null
  paper_id?: number | null
  url?: string | null
  abstract?: string | null
  source?: string
}

export interface DirectionPaper {
  duplicate_of?: number | null
  id: number
  reference_role?: 'representative' | 'background'
  input_kind: string
  raw_input: string
  paper_id: number | null
  title: string | null
  authors: string[]
  year: number | null
  abstract_available: boolean
  abstract: string | null
  url: string | null
  doi: string | null
  arxiv: string | null
  material_level: string
  parse_status: 'pending' | 'resolved' | 'ambiguous' | 'failed' | 'user_only'
  parse_error: string | null
  source: string
  candidates: DirectionPaperCandidate[]
  verified: boolean
  private_file_id: number | null
}

export interface RecommendationDirectionEvidence {
  direction_id: number
  version_id: number | null
  version_no: number | null
  direction_name: string
  confirmed_at: string | null
  hit_concepts: string[]
  reason: string
  score: number
}

export interface DirectionStructured {
  normalized_name: string
  normalized_name_en: string
  overview: string
  core_questions: string[]
  methods: string[]
  tasks: string[]
  research_objects: string[]
  keywords_zh: string[]
  keywords_en: string[]
  boundaries: string
  representative_papers: { ref_id: number; title: string }[]
  matching_summary: string
  pending_items: string[]
  conflicts: string[]
  field_basis: Record<string, { source: string; ref_ids: number[]; note: string }>
}

export interface DirectionVersion {
  id: number
  version_no: number
  relation_type: 'primary' | 'focus'
  structured: DirectionStructured
  excluded_topics: string[]
  paper_count: number
  generation_meta: Record<string, unknown>
  confirmed_at: string | null
  papers?: DirectionPaper[]
}

export interface DirectionDraft {
  revision: number
  name: string
  description: string
  relation_type: 'primary' | 'focus'
  excluded_topics: string[]
  structured: DirectionStructured
  structured_source: string | null
  generated_revision: number | null
  generated_hash: string | null
  generated_at: string | null
  generation_error: string | null
  stale: boolean
  paper_count: number
  verified_paper_count: number
  papers: DirectionPaper[]
  conflicts_acknowledged: boolean
}

export interface DirectionTask {
  id: string
  status: 'queued' | 'running' | 'succeeded' | 'failed' | 'expired'
  phase: string
  error_code: string | null
  error_message: string | null
  input_revision: number
  result_revision: number | null
  created_at: string | null
  finished_at: string | null
}

export interface DirectionItem {
  id: number
  name: string
  relation_type: 'primary' | 'focus'
  state: DirectionState
  draft_revision: number
  draft_status: string
  updated_at: string
  archived: boolean
  active_version: DirectionVersion | null
  draft?: DirectionDraft
  tasks?: DirectionTask[]
}

export interface DirectionDetail extends DirectionItem {
  draft: DirectionDraft
  tasks: DirectionTask[]
}

export interface DirectionListResponse {
  recommendations_enabled?: boolean
  enabled: boolean
  limits: DirectionLimits
  items: DirectionItem[]
}

export interface AcademicProfileDirection {
  direction_id: number
  version_id: number
  version_no: number
  relation_type: 'primary' | 'focus'
  structured: DirectionStructured
  excluded_topics: string[]
  confirmed_at: string | null
  papers: DirectionPaper[]
}

export interface AcademicProfile {
  enabled: boolean
  has_confirmed_directions: boolean
  primary_direction_id?: number | null
  directions: AcademicProfileDirection[]
  generated_at?: string
}

export interface DirectionHistory {
  direction_id: number
  versions: DirectionVersion[]
  events: {
    id: number
    action: string
    summary: Record<string, unknown>
    from_version_no: number | null
    to_version_no: number | null
    created_at: string
  }[]
}

export type LabDirectionStatus = 'pending' | 'active' | 'rejected' | 'withdrawn' | 'archived'
export type LabMaterialKind = 'paper' | 'blog' | 'news' | 'report' | 'other'
export type LabMaterialSource = 'pdf_upload' | 'url' | 'manual' | 'library'
export type LabMaterialProcessing = 'uploaded' | 'extracting' | 'ready' | 'failed'
export type LabMaterialAi = 'pending' | 'running' | 'succeeded' | 'failed' | 'skipped'

export interface LabAccountItem {
  account_id: number
  username: string
  display_name: string
}

export interface LabDirectionCounts {
  total: number
  paper: number
  blog: number
  news: number
  report: number
  other: number
  processing: number
  failed: number
}

export interface LabDirectionEventItem {
  id: number
  action: string
  material_id: number | null
  actor_kind: string
  actor_name: string | null
  payload: Record<string, unknown>
  created_at: string
}

export interface LabSimilarDirection {
  id: number
  name: string
  status: LabDirectionStatus
  similarity: number
}

export interface LabDirectionItem {
  member_count?: number
  joined_by_me?: boolean
  can_join?: boolean
  can_leave?: boolean
  members?: { account_id: number; display_name: string; is_me?: boolean; is_owner?: boolean; joined_at: string | null }[]
  recommendation_profile?: {
    source: string; status: string; version: number
    field_sources?: Record<string, number[]>
    overrides?: Record<string, unknown>
    payload: { overview?: string; keywords?: string[]; excluded_topics?: string[]; boundaries?: string }
    coverage: { total: number; included: number; limited: boolean }
    materials: { id: number; title: string; kind: string }[]
  }
  id: number
  name: string
  description: string
  status: LabDirectionStatus
  owner: LabAccountItem | null
  owner_account_id: number | null
  creator: LabAccountItem | null
  created_by_account_id: number | null
  rejection_reason: string | null
  approved_at: string | null
  archived_at: string | null
  created_at: string
  updated_at: string
  counts: LabDirectionCounts
  can_edit: boolean
  can_archive: boolean
  can_restore: boolean
  can_delete: boolean
  events?: LabDirectionEventItem[]
  similar?: LabSimilarDirection[]
}

export interface LabDirectionLimits {
  max_upload_mb: number
  max_pdf_pages: number
  max_materials_per_direction: number
  similarity_threshold: number
}

export interface LabDirectionListResponse extends PageResult<LabDirectionItem> {
  enabled: boolean
  limits: LabDirectionLimits
}

export interface LabMaterialItem {
  id: number
  direction_id: number
  kind: LabMaterialKind
  kind_source: 'user' | 'auto' | 'ai' | 'library'
  fetch_provider?: 'direct' | 'firecrawl' | null
  fetch_fallback?: string | null
  fetch_body_chars?: number | null
  title: string
  authors: string[]
  year: number | null
  venue: string | null
  doi: string | null
  arxiv_id: string | null
  url: string | null
  abstract: string | null
  excerpt: string | null
  summary_zh: string | null
  tags: string[]
  source_kind: LabMaterialSource
  processing_status: LabMaterialProcessing
  ai_status: LabMaterialAi
  error_message: string | null
  has_file: boolean
  paper_id: number | null
  duplicate_of_material_id: number | null
  contributor: LabAccountItem | null
  created_at: string
  updated_at: string
  can_edit: boolean
  can_delete: boolean
  can_retry: boolean
}

export type LabMaterialListResponse = PageResult<LabMaterialItem>

export interface LabMaterialCreatePayload {
  source_kind: 'manual' | 'url' | 'library'
  kind?: LabMaterialKind
  title?: string
  authors?: string[]
  year?: number | null
  venue?: string | null
  doi?: string | null
  arxiv_id?: string | null
  url?: string | null
  abstract?: string | null
  excerpt?: string | null
  summary_zh?: string | null
  tags?: string[]
  paper_ids?: number[]
}

export interface LabMaterialPatchPayload {
  kind?: LabMaterialKind
  title?: string
  authors?: string[]
  year?: number | null
  venue?: string | null
  doi?: string | null
  arxiv_id?: string | null
  url?: string | null
  abstract?: string | null
  excerpt?: string | null
  summary_zh?: string | null
  tags?: string[]
}

export interface LabPaperSearchItem {
  paper_id: number
  title: string
  authors: string[]
  year: number | null
  doi: string | null
  source: string
  has_summary: boolean
}

export interface LabUploadResult {
  duplicate: boolean
  material: LabMaterialItem
}

export type ZoteroMode = 'disabled' | 'local' | 'web'
export type ZoteroWebPdfStrategy = 'zotero_storage' | 'webdav' | 'linked_url' | 'skip'
export type ZoteroExportStatus = 'queued' | 'running' | 'succeeded' | 'partial' | 'failed'

export interface ZoteroDiagnostics {
  local_running: boolean
  local_version: string | null
  local_write_supported: boolean
  local_api_enabled: boolean
  desktop_sync_protocol: 'zotero' | 'webdav' | 'disabled' | 'unknown'
  desktop_webdav_host: string | null
  mismatch_warning: string | null
}

export interface ZoteroStatusResponse {
  mode: ZoteroMode
  library_id: string
  authorized: boolean
  can_read: boolean
  can_write: boolean
  reason_code: string | null
  error_message?: string | null
  total: number
  diagnostics?: ZoteroDiagnostics | null
}

export interface ZoteroCollection {
  key: string
  name: string
  parent_key: string | null
  path: string
  can_write: boolean
}

export interface ZoteroCollectionsResponse {
  mode: ZoteroMode
  library_id: string
  default_collection_key: string
  authorized: boolean
  can_read?: boolean
  can_write: boolean
  reason_code: string | null
  error_message?: string | null
  items: ZoteroCollection[]
  total: number
  page: number
  page_size: number
}

export interface ZoteroSettings {
  mode: ZoteroMode
  library_id: string
  default_collection_key: string
  auto_export_must_read: boolean
  local_authorized: boolean
  web_configured: boolean
  web_pdf_strategy?: ZoteroWebPdfStrategy
  webdav_configured?: boolean
  webdav_url?: string
  webdav_username?: string
  external_transfer_notice: string
  diagnostics?: ZoteroDiagnostics | null
}

export interface ZoteroExportReceipt {
  export_id: string
  paper_id: number
  status: ZoteroExportStatus
  mode: 'local' | 'web'
  library_id: string
  collection_key: string
  collection_path: string
  trigger: 'manual' | 'auto'
  item_key: string | null
  note_key: string | null
  recommendation_note_key?: string | null
  notes_expected?: number
  note_version?: string
  note_upgrade_available?: boolean
  pdf_status?: 'pending' | 'saved' | 'unavailable' | 'failed' | 'skipped' | null
  pdf_attachment_key?: string | null
  pdf_detail?: string | null
  retryable: boolean
  error_code: string | null
  error_message: string | null
  created_at: string
  finished_at: string | null
}
