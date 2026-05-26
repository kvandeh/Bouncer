let _activeMenu = null

function openMenu(triggerOrEvent, items) {
  closeMenu()

  const menu = document.createElement('div')
  menu.className = 'bouncer-menu'

  items.forEach(item => {
    const btn = document.createElement('button')
    btn.textContent = item.label
    if (item.danger) btn.classList.add('danger')
    btn.addEventListener('click', e => {
      e.stopPropagation()
      closeMenu()
      item.action()
    })
    menu.appendChild(btn)
  })

  // Render off-screen first to measure dimensions
  menu.style.top = '-9999px'
  menu.style.left = '-9999px'
  document.body.appendChild(menu)
  _activeMenu = menu

  const mw = menu.offsetWidth
  const mh = menu.offsetHeight
  const vw = window.innerWidth
  const vh = window.innerHeight

  let top, left

  if (triggerOrEvent instanceof MouseEvent || triggerOrEvent instanceof PointerEvent) {
    top = triggerOrEvent.clientY + 4
    left = triggerOrEvent.clientX
  } else {
    const r = triggerOrEvent.getBoundingClientRect()
    top = r.bottom + 4
    left = r.right - mw
  }

  // Keep within viewport
  if (top + mh > vh - 8) top = top - mh - 8
  if (left < 8) left = 8
  if (left + mw > vw - 8) left = vw - mw - 8

  menu.style.top = top + 'px'
  menu.style.left = left + 'px'
}

function closeMenu() {
  if (_activeMenu) {
    _activeMenu.remove()
    _activeMenu = null
  }
}

document.addEventListener('click', () => closeMenu())
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeMenu() })
