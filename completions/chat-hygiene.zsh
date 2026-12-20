#compdef chat-hygiene chr chz

_chat_hygiene() {
  local -a cmds
  cmds=(
    'help:Full guide with examples'
    'h:Alias for help'
    'report:Rank chats by size (--db for the Cursor database)'
    'r:Alias for report'
    'show:Everything one chat occupies'
    'inspect:Alias for show'
    'check:List undismissed offenders'
    'c:Alias for check'
    'dismiss:Stop nudges for chat id(s)'
    'd:Alias for dismiss'
    'undismiss:Clear dismissal(s)'
    'ud:Alias for undismiss'
    'snip:Sample head/tail for summarization'
    'x:Alias for snip'
    'preview:Dry-run from→to paths + snip'
    'p:Alias for preview'
    'select:Print selected ids'
    's:Alias for select'
    'compress:Zip chat, store summary, leave stub'
    'zip:Alias for compress'
    'z:Alias for compress'
    'expand:Restore chat from zip, or a purge run with --run'
    'unzip:Alias for expand'
    'purge:Delete chat leftovers older than an age, files and database'
    'prune:Alias for purge'
    'clean:Alias for purge'
    'delete:Delete chosen chats: files and database rows (plan only without --yes)'
    'del:Alias for delete'
    'remove:Alias for delete'
    'status:Background job progress, time left, space ledger'
    'st:Alias for status'
    'compact:Return free database space to disk'
    'vacuum:Alias for compact'
    'schedule:Install, remove or check a recurring purge'
  )

  _arguments -C \
    '1:command:->cmds' \
    '*::arg:->args'

  case $state in
    cmds)
      _describe -t commands 'chat-hygiene command' cmds
      ;;
    args)
      case $words[1] in
        help|h|doc|docs)
          _arguments '*:topic:(overview stack architecture report show check preview snip compress expand purge delete status ledger compact schedule database dismiss examples naming paths agents flags)'
          ;;
        report|r)
          _arguments \
            '--all[all projects]' \
            '--top[top N]:n:' \
            '--all-rows[every chat]' \
            '--db[Cursor database summary]' \
            '--refresh[update the chat index first]' \
            '--wait[build a missing index in the foreground]' \
            '*:path:_files -/'
          ;;
        show|inspect)
          _arguments '--refresh[update the chat index first]' '--verbose[list linked files]' '1:chat id:'
          ;;
        check|c)
          _arguments '--all[all projects]' '*:path:_files -/'
          ;;
        compress|zip|z)
          _arguments \
            '--top[top N]:n:' \
            '--rank[ranks A-B]:spec:' \
            '--all[all projects]' \
            '--summary[INPUT summary file]:file:_files' \
            '--summary-dir[INPUT summary dir]:dir:_files -/' \
            '--path[project path]:dir:_files -/' \
            '*:chat id:'
          ;;
        expand|unzip|restore)
          _arguments \
            '--zip[backup zip]:file:_files' \
            '--run[purge run id to undo]:run id:' \
            '--path[project path]:dir:_files -/' \
            '*:chat id:'
          ;;
        purge|prune|clean)
          _arguments \
            '--older-than[age cutoff, e.g. 14d]:age:' \
            '--scope[scopes]:scope:(all transcripts assets tools logs appcache workspace history chats blobs)' \
            '--path[project path]:dir:_files -/' \
            '--dry-run[show what would be deleted]' \
            '--verbose[list largest units]' \
            '--wait[run the database part in the foreground]' \
            '--quiet[print only the final ledger]'
          ;;
        delete|del|remove)
          _arguments \
            '--top[top N]:n:' \
            '--rank[ranks A-B]:spec:' \
            '--all[all projects]' \
            '--path[project path]:dir:_files -/' \
            '--yes[actually delete]' \
            '--dry-run[print the plan only]' \
            '--no-backup[skip the undo zip]' \
            '--force[also delete pinned or open chats]' \
            '*:chat id:'
          ;;
        status|st)
          _arguments '--watch[refresh until the run ends]' '--history[list past runs]' '1:run id:'
          ;;
        compact|vacuum)
          _arguments '--dry-run[show what compaction would return]' '--no-wait[do not wait for Cursor to close]'
          ;;
        schedule)
          _arguments \
            '1:action:(install remove status)' \
            '--older-than[age for the scheduled purge]:age:' \
            '--every[interval]:interval:(hourly daily weekly)'
          ;;
        preview|p|dry-run|snip|x|sample|extract|select|s|dismiss|d|undismiss|ud)
          _arguments \
            '--top[top N]:n:' \
            '--rank[ranks A-B]:spec:' \
            '--all[all projects]' \
            '--path[project path]:dir:_files -/' \
            '*:chat id:'
          ;;
      esac
      ;;
  esac
}

compdef _chat_hygiene chat-hygiene
compdef _chat_hygiene chr
compdef _chat_hygiene chz
