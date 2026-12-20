# bash completion for chat-hygiene
_chat_hygiene() {
  local cur prev cmds
  COMPREPLY=()
  cur="${COMP_WORDS[COMP_CWORD]}"
  prev="${COMP_WORDS[COMP_CWORD-1]}"
  cmds="help h doc docs report r show inspect check c dismiss d undismiss ud snip x sample extract preview p dry-run select s compress zip z expand unzip restore purge prune clean delete del remove status st compact vacuum schedule"

  if [[ ${COMP_CWORD} -eq 1 ]]; then
    COMPREPLY=( $(compgen -W "${cmds}" -- "${cur}") )
    return 0
  fi

  case "${COMP_WORDS[1]}" in
    help|h|doc|docs)
      COMPREPLY=( $(compgen -W "overview stack architecture report show check preview snip compress expand purge delete status ledger compact schedule database dismiss examples naming paths agents flags" -- "${cur}") )
      ;;
    compress|zip|z)
      case "${prev}" in
        --summary|--summary-dir|--path|--zip) COMPREPLY=( $(compgen -f -- "${cur}") );;
        *) COMPREPLY=( $(compgen -W "--top --rank --all --summary --summary-dir --path" -- "${cur}") );;
      esac
      ;;
    expand|unzip|restore)
      case "${prev}" in
        --zip|--path) COMPREPLY=( $(compgen -f -- "${cur}") );;
        *) COMPREPLY=( $(compgen -W "--zip --run --path" -- "${cur}") );;
      esac
      ;;
    purge|prune|clean)
      case "${prev}" in
        --scope) COMPREPLY=( $(compgen -W "all transcripts assets tools logs appcache workspace history chats blobs" -- "${cur}") );;
        --path) COMPREPLY=( $(compgen -d -- "${cur}") );;
        *) COMPREPLY=( $(compgen -W "--older-than --scope --path --dry-run --verbose --wait --quiet" -- "${cur}") );;
      esac
      ;;
    delete|del|remove)
      COMPREPLY=( $(compgen -W "--top --rank --all --path --yes --dry-run --no-backup --force" -- "${cur}") )
      ;;
    show|inspect)
      COMPREPLY=( $(compgen -W "--refresh --verbose" -- "${cur}") )
      ;;
    status|st)
      COMPREPLY=( $(compgen -W "--watch --history" -- "${cur}") )
      ;;
    compact|vacuum)
      COMPREPLY=( $(compgen -W "--dry-run --no-wait" -- "${cur}") )
      ;;
    schedule)
      if [[ ${COMP_CWORD} -eq 2 ]]; then
        COMPREPLY=( $(compgen -W "install remove status" -- "${cur}") )
      else
        case "${prev}" in
          --every) COMPREPLY=( $(compgen -W "hourly daily weekly" -- "${cur}") );;
          *) COMPREPLY=( $(compgen -W "--older-than --every" -- "${cur}") );;
        esac
      fi
      ;;
    preview|p|dry-run|snip|x|sample|extract|select|s|dismiss|d|undismiss|ud)
      COMPREPLY=( $(compgen -W "--top --rank --all --path" -- "${cur}") )
      ;;
    report|r)
      COMPREPLY=( $(compgen -W "--all --top --all-rows --db --refresh --wait" -- "${cur}") )
      ;;
    check|c)
      COMPREPLY=( $(compgen -W "--all" -- "${cur}") )
      ;;
  esac
}
complete -F _chat_hygiene chat-hygiene
complete -F _chat_hygiene chr
complete -F _chat_hygiene chz
