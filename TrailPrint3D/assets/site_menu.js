// The top row of the sidebar, the same as in the web app: logo and name (a link to
// the website), a menu button (three lines) and the Discord invite at the right
// end. The menu is a dropdown with the website's pages and a row of icons.
// picker_ui.js calls tp3dSiteRow when it builds the heading.
(function() {
    var LINKS = [
        ['How to', 'Step-by-step guide', 'https://trailprint3d.com/howto.html'],
        ['Examples', 'Printed maps for inspiration', 'https://trailprint3d.com/examples.html'],
        ['Filaments', 'Recommended filaments for maps', 'https://trailprint3d.com/filaments.html'],
        ['Web app', 'TrailPrint3D in the browser', 'https://app.trailprint3d.com/']
    ];
    var MENU_ICON = '<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M4 6h16M4 12h16M4 18h16"/></svg>';
    var INSTAGRAM_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="currentColor"><path d="M12 0C8.74 0 8.333.015 7.053.072 5.775.132 4.905.333 4.14.63c-.789.306-1.459.717-2.126 1.384S.935 3.35.63 4.14C.333 4.905.131 5.775.072 7.053.012 8.333 0 8.74 0 12c0 3.259.014 3.668.072 4.948.2 4.358 2.618 6.78 6.98 6.98C8.333 23.986 8.741 24 12 24c3.259 0 3.668-.014 4.948-.072 4.354-.2 6.782-2.618 6.979-6.98.059-1.28.073-1.689.073-4.948 0-3.259-.014-3.667-.072-4.947-.196-4.354-2.617-6.78-6.979-6.98C15.668.014 15.259 0 12 0zm0 2.16c3.203 0 3.585.016 4.85.071 3.252.148 4.771 1.691 4.919 4.919.058 1.265.069 1.645.069 4.849 0 3.205-.012 3.584-.069 4.849-.149 3.225-1.664 4.771-4.919 4.919-1.266.058-1.644.07-4.85.07-3.204 0-3.584-.012-4.849-.07-3.26-.149-4.771-1.699-4.919-4.92-.058-1.265-.07-1.644-.07-4.849 0-3.203.013-3.585.07-4.849.149-3.227 1.664-4.771 4.919-4.919 1.266-.057 1.645-.069 4.849-.069zm0 3.84c-3.403 0-6.162 2.759-6.162 6.162s2.759 6.163 6.162 6.163 6.162-2.76 6.162-6.163c0-3.403-2.759-6.162-6.162-6.162zM12 16c-2.209 0-4-1.79-4-4 0-2.209 1.791-4 4-4s4 1.791 4 4c0 2.21-1.791 4-4 4zm6.406-11.845c-.796 0-1.441.645-1.441 1.44s.645 1.44 1.441 1.44c.795 0 1.439-.645 1.439-1.44s-.644-1.44-1.439-1.44z"/></svg>';
    var YOUTUBE_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="currentColor"><path d="M23.498 6.186a3.016 3.016 0 0 0-2.122-2.136C19.505 3.545 12 3.545 12 3.545s-7.505 0-9.377.505A3.017 3.017 0 0 0 .502 6.186C0 8.07 0 12 0 12s0 3.93.502 5.814a3.016 3.016 0 0 0 2.122 2.136c1.871.505 9.376.505 9.376.505s7.505 0 9.377-.505a3.015 3.015 0 0 0 2.122-2.136C24 15.93 24 12 24 12s0-3.93-.502-5.814zM9.545 15.568V8.432L15.818 12l-6.273 3.568z"/></svg>';
    var COFFEE_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        + '<path d="M4 9h13v5a5 5 0 0 1-5 5H9a5 5 0 0 1-5-5V9Z"/><path d="M17 10h1.5a2.5 2.5 0 0 1 0 5H17"/>'
        + '<path d="M8 3c-.6.8-.6 1.7 0 2.5M12 3c-.6.8-.6 1.7 0 2.5"/></svg>';
    // Name, address, icon, color on hover and focus.
    var SOCIAL = [
        ['Instagram', 'https://www.instagram.com/emgi3d/', INSTAGRAM_ICON, '#E4405F'],
        ['YouTube', 'https://www.youtube.com/@EmGi_', YOUTUBE_ICON, '#FF0033'],
        ['Buy me a Coffee', 'https://buymeacoffee.com/EmGi', COFFEE_ICON, '#FFDD00']
    ];

    // Opens in a new tab, so the map being worked on stays open.
    function link(className, href) {
        var a = document.createElement('a');
        if (className) a.className = className;
        a.href = href;
        a.target = '_blank';
        a.rel = 'noopener';
        return a;
    }

    function buildMenu(button) {
        var menu = document.createElement('nav');
        menu.id = 'tp3dSiteMenu';
        menu.className = 'tp3d-menu';
        menu.hidden = true;
        menu.setAttribute('aria-label', 'More pages');
        // Map files (map_file.js).
        var file = document.createElement('input');
        file.type = 'file';
        file.accept = '.tp3d,application/json';
        file.hidden = true;
        file.addEventListener('change', function() {
            var picked = file.files[0];
            file.value = '';
            if (picked) window.tp3dOpenMapFile(picked);
        });
        var open = document.createElement('button');
        open.type = 'button';
        var openNote = document.createElement('small');
        openNote.textContent = 'Build a map again from a .tp3d file';
        open.append('Open map file', openNote);
        open.addEventListener('click', function() { close(); file.click(); });
        menu.append(open, file, document.createElement('hr'));
        LINKS.forEach(function(item) {
            var a = link('', item[2]);
            var note = document.createElement('small');
            note.textContent = item[1];
            a.append(item[0], note);
            menu.appendChild(a);
        });
        menu.appendChild(document.createElement('hr'));
        var social = document.createElement('div');
        social.className = 'tp3d-menu-social';
        SOCIAL.forEach(function(item) {
            var a = link('', item[1]);
            a.title = item[0];
            a.setAttribute('aria-label', item[0]);
            a.style.setProperty('--brand', item[3]);
            a.innerHTML = item[2];
            social.appendChild(a);
        });
        menu.appendChild(social);
        // In the body, not the sidebar: that one scrolls and would cut it off.
        document.body.appendChild(menu);

        function close() {
            menu.hidden = true;
            button.setAttribute('aria-expanded', 'false');
        }
        button.addEventListener('click', function() {
            if (!menu.hidden) { close(); return; }
            menu.hidden = false;
            button.setAttribute('aria-expanded', 'true');
            var at = button.getBoundingClientRect();
            menu.style.top = (at.bottom + 6) + 'px';
            menu.style.maxHeight = (innerHeight - at.bottom - 14) + 'px';
            menu.style.left = Math.max(8, Math.min(at.left, innerWidth - menu.offsetWidth - 8)) + 'px';
            menu.scrollTop = 0;
        });
        menu.addEventListener('click', function(e) { if (e.target.closest('a')) close(); });
        // Capture: the map stops its own pointer events from getting this far.
        document.addEventListener('pointerdown', function(e) {
            if (!menu.hidden && !menu.contains(e.target) && !button.contains(e.target)) close();
        }, true);
        document.addEventListener('keydown', function(e) {
            if (menu.hidden) return;
            if (e.key === 'Escape') {
                e.stopPropagation();
                close();
                button.focus();
            } else if (e.key === 'Tab' && !e.shiftKey && document.activeElement === button) {
                // The menu is at the end of the page: Tab goes from the button into it.
                e.preventDefault();
                menu.querySelector('button').focus();
            }
        }, true);
        menu.addEventListener('focusout', function(e) {
            if (e.relatedTarget && !menu.contains(e.relatedTarget)) close();
        });
        window.addEventListener('resize', close);
    }

    // *discord*: the invite link, built by picker_ui.js.
    window.tp3dSiteRow = function(discord) {
        var row = document.createElement('div');
        row.className = 'tp3d-home-row';
        var home = link('tp3d-home-link', 'https://trailprint3d.com/');
        home.title = 'Open trailprint3d.com';
        home.innerHTML = '<img src="/look/logo.svg" alt="" width="28" height="28"><span translate="no">TrailPrint3D</span>';
        var button = document.createElement('button');
        button.type = 'button';
        button.className = 'tp3d-menu-btn';
        button.title = 'More pages';
        button.setAttribute('aria-label', 'More pages');
        button.setAttribute('aria-expanded', 'false');
        button.setAttribute('aria-controls', 'tp3dSiteMenu');
        button.innerHTML = MENU_ICON;
        buildMenu(button);
        row.append(home, button, discord);
        return row;
    };
})();
