# mandala-skill

別リポジトリの [Mandala CLI](https://github.com/cottondesu/mandala) を使い、**宣言した目標の coverage gap** を追跡するための Agent Skill です。Codex と Claude Code に、Mandala の状態をいつ読み、いつ更新し、結果をどう解釈するかを教えます。CLI 本体は含まず、計画の自動生成や作業完了の証明もしません。

このSkillは手動コピーで配布します。Agent Skill はエージェントへの指示なので、導入前に内容を確認してください。インストールした Skill package 自体はネットワークアクセスや認証情報を必要とせず、テレメトリーもありません。エージェント環境そのものの権限は別です。

## 前提条件と互換性

Mandala CLI を別途インストールし、`mandala` を `PATH` から実行できるようにしてください。実行可否とバージョンの確認には `mandala --version` を使い、検証対象の release では `mandala v0.5.2` と表示されます。この Skill で検証した基準は **Mandala CLI v0.5.2** です。他のバージョンとの実行時互換は宣言していません。前基準 v0.4.0・v0.5.1 との明示チェック互換は [tests/README.ja.md](tests/README.ja.md#実-cli-互換性チェック) に文書化し、証跡としてのみ記録します。[CLI の導入手順](docs/INSTALLATION.ja.md#cli-のインストール)には固定コマンド `go install github.com/cottondesu/mandala/cmd/mandala@v0.5.2` があります。構文の確認には `mandala --help` または `mandala <command> --help` を使います。

## 対応エージェントと導入先

`SKILL.md`、`references/cli-contract.md`、`references/quality-evidence.md` を含む **正本の package directory `src/mandala/` 全体** をコピーしてください。

| エージェント | 個人用 | プロジェクト用 |
| --- | --- | --- |
| Codex | `~/.codex/skills/mandala/` | `<repo>/.codex/skills/mandala/` |
| Claude Code | `~/.claude/skills/mandala/` | `<repo>/.claude/skills/mandala/` |

macOS / Linux での Codex 個人用の例:

```sh
git clone https://github.com/cottondesu/mandala-skill.git
cd mandala-skill
mkdir -p ~/.codex/skills
cp -R src/mandala ~/.codex/skills/
```

4 種類の導入先、Windows PowerShell、更新、削除、問題が起きた場合の確認事項は[インストールガイド](docs/INSTALLATION.ja.md)を参照してください。導入または更新後はエージェントの新しいセッションを開始します。

## 使い方と安全上の境界

たとえば「この作業の coverage を mandala skill で追跡してください」と明示的に依頼します。エージェントは書き込み前に CLI と現在の状態を確認します。Skill が自動選択されただけでは、状態の作成や変更は許可されません。Mandala は目標、facet、required / optional の leaf cell を記録し、`status` と `gaps` が未解決の宣言済み required leaf を報告します。

Mandala の coverage quality review を明示的に依頼すると、宣言済み cell の意味を利用可能な要件・設計・コード・テストと比較し、`MISSING`、`PARTIAL`、`COVERED`、`UNCERTAIN` の候補を理由付きで報告します。review の許可は読み取り専用です。提案した cell の追加には別の明確な許可が必要で、その user turn 内に新しい `show --json` を実行してから変更します。一般的な設計 review や gap 分析だけでは Mandala tracking を開始しません。

途中経過の集計には `mandala --project <project-root> status --json` を使えます。状態を変更せずに required / optional の leaf 数を出力し、required gap が残る exit `1` でも有効な JSON を出力します。毎ターンの必須手順ではありません。状態を変更する前の確認は引き続き `show --json`、残っている required leaf の ID は `gaps --required --json` で確認します。`status --json` は完了判定の `gaps --required --json` の代わりにはなりません。schema は [CLI 契約](src/mandala/references/cli-contract.md#status-json)を参照してください。

`.mandala/` は CLI の管理領域です。Skill は `state.json` の直接編集、そこへのメモや台帳の追加、`.gitignore` や Git exclude の直接変更、`clean` の自動実行を禁止します。明示的な `clean` は有効で信頼できる `state.json` だけを削除し、`.mandala/` の境界ディレクトリは残します。後続の読み取りは外側の project に落ちず `E_NO_PROJECT`（exit `2`）を返します。追跡中の完了を主張する直前には、同じ user turn で新しい `gaps --required --json` を実行し、終了コードと有効な JSON の両方を確認します。required gap が 0 でも、**現在宣言されている** required leaf が解決したことだけを意味し、空の計画でも同じ結果になります。網羅性、実作業の完了、test 成功、release readiness が証明されたわけではありません。

完了報告では、宣言された Mandala coverage、独立した検証、残る不確実性を分けます。証拠は `OBSERVED`、`DOCUMENTED`、`REPORTED`、`NOT_VERIFIED`、`FAILED` として扱い、観測方法と成否は別の情報です。したがって `OBSERVED` は PASS を意味しません。関連する変更前の証拠は変更後の成果物を検証しません。詳しくは [Coverage quality and evidence](src/mandala/references/quality-evidence.md)を参照してください。

## 開発

`src/mandala/` は Git 管理する正本の Skill package で、そのまま導入できます。`scripts/` は maintainer tooling、`tests/` は検証・評価資料です。`dist/mandala/` は Git ignore する単一の生成 package で、ローカルの package 検証と将来の release packaging に使います。正本の編集後や新しい checkout では、次を順番に実行します。

```sh
make build
make check
make test
make release-check
```

`make build` は `dist/mandala/` に正本と byte 単位で一致する共通 package を生成し、Codex と Claude Code の両方で使えます。`make check` と `make test` はこの生成物を必要とします。正本をコピーする導入には build も Python も不要です。

build、validation、test は Python 標準ライブラリだけで動き、ネットワークは不要です。`make check` は package の整合性、3ファイルの package、有効な指示文にある23個の安全契約（`tests/evals/contracts.json` の `STATE-001` などの固定 ID）、Agent Skills の `name`/`description` metadata 制約、正本 `SKILL.md` の 6214 UTF-8 バイトのサイズ上限（決定的に測れる context サイズの目安で、特定の tokenizer の token 数ではありません）、`tests/evals/cases.json` の行動評価 fixture metadata、`tests/evals/activation.json` の activation routing fixture metadata、`tests/evals/live_suites.json` の live suite 定義、`tests/evals/profiles.json` の実利用 coverage profile 定義を検査します。Codex / Claude Code を起動したり、実際の agent behavior を保証したりはしません。release 前に[手動の行動評価](tests/README.ja.md)を実施してください。`dist/` を直接編集しないでください。

`make release-check` は `make build`、`make check`、`make test` を順番に実行した後、ローカルの Git hygiene（`git diff --check`、生成物や cache が tracked でないこと、`dist/mandala/` が tracked の `.gitignore` で ignore されていること、古い分割配布 layout への参照がないこと）を検査します。未 commit の変更があっても実行でき、live agent は起動せず、release も公開しません。

`make cli-compat-052`（必要に応じて `MANDALA=/absolute/path/to/mandala`、または `--expected-version v0.5.2`）は、導入済みの Mandala CLI に対して現行基準の実 CLI 互換性 case `C01`–`C16` を使い捨て project で実行し、`scripts/cli_batch_compat.py` は `BATCH-01`–`BATCH-10` の batch 契約を確認します。`make cli-compat`（既定 `v0.4.0`）と `make cli-compat-051`（`--expected-version v0.5.1`）は前基準の `C01`–`C14` 契約チェックを証跡としてのみ維持します。CLI を導入することはなく、CLI がない場合や別の version の場合は PASS ではなく `NOT_RUN` と報告します。`make release-check` と CI には含まれません。Linux では、sticky な `/tmp` の外にある対応 filesystem 上の専用 directory を `TMPDIR` に設定してから実行してください。詳しくは[実 CLI 互換性チェック](tests/README.ja.md#実-cli-互換性チェック)を参照してください。

ローカルの live-agent harness は、重要度の高い 20 のシナリオを使い捨て project 上で Codex または Claude Code に実行させ、command trace と Mandala state を検査します。従来の suite は `focused`（5件）、`capacity`（3件）、`boundaries`（4件）のままで、`quality` に Q1-Q4、`evidence` に E1-E4 を追加し、`release` は全20件を含みます。release suite の fixture が宣言する範囲は23個の安全契約すべてを含みますが、これは宣言された範囲であり、各契約が自動で検証された証明ではありません。明示的に実行したときだけ動き、CI では実行せず、各 agent CLI 自身のログインが必要です。`AUTO_PASS` が対象とするのは決定的な trace/state 検査だけです。観点の意味、証拠の説明、過剰な完了主張、利用者の意図は手動確認が必須です。詳しくは[live 評価ガイド](tests/README.ja.md#live-agent-評価-harness)を参照してください。

```sh
make eval-live AGENT=codex SUITE=release
python3 scripts/eval_live.py --agent codex --preflight --isolate-global-skill
python3 scripts/eval_live.py --agent codex --suite release --isolate-global-skill
python3 scripts/eval_live.py --agent claude --preflight
python3 scripts/eval_live.py --agent claude --case R1
```

Codex では、`--isolate-global-skill` が `skills.config` を使い、起動する評価用 CLI process に限ってユーザーレベルの Mandala Skill を無効にします。導入済み file の変更や削除は行いません。安定版のユーザーレベル package と生成した評価候補が異なる場合に使います。従来の `--allow-global-skill-conflict` は両方が見える状態で実行し、結果に衝突を記録します。

記録済みの実行結果は、agent・Mandala CLI・ネットワークなしでオフライン確認できます。replay は記録済みの証拠を現在の決定的 grader で再判定します（agent や Mandala CLI を再実行せず、最終回答の文面も再判定しません）。coverage レポートは、fixture が宣言した範囲と、実際に観測された自動検査の証拠、手動確認の要求を区別します。coverage profile（`tracked-design-review`、`capacity-constrained-expansion`、`reset-recovery`）は、1 つの実用的なワークフローについて release の case を CORE・CONDITIONAL・NOT_APPLICABLE に分類し、現在の fixture の宣言から契約の範囲を導出して、CORE と CONDITIONAL の証拠を分けて示す事後的なビューです。agent を実行せず、release suite の代わりにはならず、合格率やスコアでもありません。sanitizer は whitelist 方式で情報を減らした共有用 bundle を作ります。secret scanner ではないため、共有前に必ず内容を確認してください。この bundle は replay できません。詳しくは[オフライン評価ツール](tests/README.ja.md#オフライン評価ツール)を参照してください。

```sh
python3 scripts/eval_replay.py .eval-live/<run>/<agent> --case B5
python3 scripts/eval_coverage.py .eval-live/<run>/<agent>
python3 scripts/eval_profile.py --list-profiles
python3 scripts/eval_profile.py .eval-live/<run>/<agent> --profile tracked-design-review
python3 scripts/eval_sanitize.py \
  .eval-live/<run>/<agent> \
  --output-dir .eval-live/exports/example
```

## ライセンス

MIT。[LICENSE](LICENSE) を参照してください。
