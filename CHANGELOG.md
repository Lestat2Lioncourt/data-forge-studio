# Changelog

All notable changes to DataForge Studio will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.6.24] - 2026-12-09

### Added
- **A new diagram is offered the workspaces of its siblings.** A workspace
  links its diagrams one by one, so a diagram created later on the same
  database was not in it. On creation, the workspaces holding other diagrams
  of that connection and database are listed, ticked, to add it in one click

## [0.6.23] - 2026-12-09

### Fixed
- **Links leaving one edge crossed each other after a group was moved**
  (`fact_Ritm` diagram). The order of the anchors on an edge now follows the
  real shape of the links rerouted around a table, and takes the hand-routed
  links of that edge into account; a path that crosses a link is searched
  again on either side of it; and a path squeezed between unrelated tables
  gives way to the next form when that one has room
- **Ungrouped FKs between the same two tables crossed each other** when drawn
  as an L (`fact_Ritm → dim_TimeSlot` with "Group FKs" off): both edges
  ordered them by name. The order on the source edge now follows from the
  order on the target edge
- **Dragging a link past the corner of its table sent the anchor to the middle
  of the new edge.** It now lands just round the corner it was dragged past
- **Renaming a diagram was not reflected in the workspaces holding it**: the
  workspace tree and the preview tabs kept the former name until reloaded. The
  link itself is by id and was never lost

### Changed
- **Diagram link badges tell a composite FK from grouped FKs**: a circle for
  several FKs grouped on one link (what "Group FKs" splits), a square for one
  composite FK (its number of columns), a circle in a square for a group
  holding a composite FK. Both used the same circle, so ungrouping seemed to
  work on some links only
- **Diagram tables and groups resize from the four edges and corners**, not
  only the right and bottom ones. The opposite edge stays where it is.
  A group resized by its left or top edge carries the tables it frames,
  which stay anchored to its top-left corner: the room opens on the right or
  at the bottom
- **A workspace shows where each diagram comes from** — connection and
  database. With diagrams from several sources they are grouped under their
  source: two diagrams of the same name (test / production) could not be told
  apart, the connection was never shown and the database not always
- **Workspace list**: a workspace shows the expand marker — it unfolds into its
  resources but nothing said so — and its name is written larger than the
  resources under it

## [0.6.22] - 2026-12-09

### Fixed
- **A diagram link could run behind a table**, which made the diagram read as
  if other relations existed. On the `fact_Incident` diagram three links out of
  eighteen did: `dim_User → dim_Site` passed behind two tables and showed up as
  a `dim_Device_Type → dim_Group` link. The auto-routing knew nothing about the
  tables standing between the two ends. It now replaces any such path by the
  cheapest clear one — sliding the anchors into a free corridor, taking the
  other L, a Z, or a new **U** form going around. A link left without any clear
  path is drawn dashed
- **An end segment could not be dragged past the corner of its table**, so a
  link could not be routed over its own table by hand. The anchor now moves to
  the adjacent edge, and back
- **A link leaving a table by an edge the auto-routing would not pick was lost
  on reload.** The sides of a hand-edited link are now read from its saved
  waypoints instead of being recomputed
- **Saved waypoints were replayed one at a time**, so a chain that did not fit
  as a whole could be accepted truncated, freezing the link on a path nobody
  drew. Chains saved by the former router (with their stub points) are restored
  correctly
- Several L links leaving one edge crossed each other; they are now nested
- A link could land exactly on the anchor of a straight link or of a
  hand-edited one; a hand-edited anchor no longer snaps back to the middle of
  its edge when the table moves
- A link could end on a segment shorter than its own arrow
- Removing a table left the drag points and labels of its links in the scene
- **An L link dragged in front of its own table kept its side anchor** and ran
  behind the table. The anchor now moves to the edge facing the other table
  and the link becomes straight
- **Dragging a link handle also moved the group (or table) left selected by a
  previous move.** Grabbing a handle now drops the selection
- **A link handle could sit behind a table and be impossible to grab.** A
  handle now goes on the visible part of its segment, and the handles stay up
  for a moment after the mouse leaves the link, so one drawn over a table can
  still be reached

### Changed
- "Add Group" left the diagram toolbar for the right-click menu of the empty
  canvas
- **A new diagram group appears in an empty spot** — the top left of the
  visible area when it is free, the nearest free place otherwise — instead of
  the middle of the view, where it framed the tables standing there and
  dragged them along when moved
- Moving a table re-routes the diagram once, instead of once per link attached
  to the table (14 full passes per mouse move for a table with 14 links)

### Added
- **Diagram: Ctrl+Z** takes back the last addition or removal of tables or
  groups (30 levels). Removing a table with the Delete key could not be undone.
  Only the objects concerned are restored — positions, sizes and hand-routed
  links included — so what was moved since stays where it is
- **Diagram: a group can be deleted together with the tables it frames** —
  second entry on the group's right-click menu; the Delete key on a selected
  group asks which
- **Diagram: right-click on the empty canvas** offers "Add group" (created at
  the click when the place is free) and "Undo"
- **Diagram: "Add referenced tables (FK)"** on the right-click menu of a table
  adds every table it points to through a foreign key — a fact table and all
  its dimensions in one go. The new tables are stacked to the right of the
  existing ones; nothing already placed is moved
- **Hand-routed diagram links are now recognisable**: each hand-placed corner
  shows a small dot, and the hover text says the link can be reset. Nothing
  told them apart before, so a link that no longer followed the auto-routing
  looked like a routing bug
- **A hand-routed link spoiled by a table move goes back to auto-routing** —
  when the move leaves it running through a table, or crossing more links than
  it did. A hand-routed link that is still fine is kept as drawn
- **Workspace export/import carries the ER diagrams**, with their layout
  (table positions and sizes, groups, hand-routed links). A diagram refers to
  its connection by name and type; on import it is attached to the matching
  connection, or skipped and reported when there is none. A diagram whose name
  already exists on that connection is imported under a suffixed name
- **New Diagram dialog**: the connection and the database are chosen in the
  dialog, the table list follows
- `er_diagram/routing.py` — the path search, as plain geometry without Qt
- `tests/test_er_routing.py` — the `fact_Incident` layout as a regression case,
  plus the routing invariants (no link through a table, orthogonality, nesting)

## [0.6.21] - 2026-08-21

### Fixed
- **A view's columns could not be expanded in the database explorer.** All five
  dialects attach columns to tables and none did for views — the node even showed
  a column count while never loading them. Columns are now fetched when the node
  is expanded, so databases made almost entirely of views pay nothing extra on
  connection, and the query runs in a worker thread rather than blocking the UI
  - SQL Server's `load_columns` joined `sys.tables`, which structurally excluded
    views; it now uses `sys.objects` filtered on tables and views
- **`load_columns` had drifted into four different signatures** while the abstract
  base declared only one. Every existing caller passed the table name alone, so
  nothing broke until the view expansion became the first caller to work without
  knowing the engine — it then raised `TypeError` on MySQL, PostgreSQL, SQLite and
  Access, silently degrading to "no columns". All six are now aligned on
  `(table_name, schema_name=None, database_name=None)`, each dialect accepting
  what it does not use
- **Closing the last tab selected the "+" tab**, showing an empty widget. It now
  falls back to the tab on the left; closing any other tab still selects the one
  on the right. Fixed in `EditableTabWidget`, so all three tab containers benefit
- **A theme change did not reach diagrams previewed in a workspace.** The scene
  background and the table stylesheets are set at construction, and only the
  editing view was reloaded. `ERDiagramScene.apply_theme()` restyles in place and
  the manager now applies it to every preview it has rendered elsewhere

### Changed
- **Diagram columns are ordered primary key, then foreign keys, then the rest.**
  The server returns physical order, so a key added late in a table's life landed
  at the bottom — the first row hidden when a table is resized smaller than its
  content. The sort is stable, preserving the original order inside each group
- The splash tagline reads "Multi-Datasource" rather than "Multi-Database",
  matching the README: the app handles more than databases

### Added
- `tests/test_schema_loader_contract.py` — asserts every loader accepts what the
  abstract base declares, so a signature can no longer drift for a dialect nobody
  has an instance of to try


## [0.6.20] - 2026-08-20

### Fixed
- **The updater launched its batch by bare name.** `cmd /c _update.bat` relies on
  cmd searching the current directory, which it refuses to do when
  `NoDefaultCurrentDirectoryInExePath=1` is set — hardened environments, or simply
  inherited from the parent shell. The console opened, printed
  `'_update.bat' is not recognized` and closed instantly. Now launched as
  `.\_update.bat`, which resolves without searching PATH and carries no space of
  its own, so it also avoids the quote-stripping an absolute path would
  reintroduce when the install folder name contains a space
- **The old window survived "update and relaunch" as an empty frame.** The close
  fix shipped in 0.6.19, but the version doing the closing is the one being
  replaced — so it only takes effect from an install that already has it. This
  release is the first that can be verified end to end from a fixed install
- The whole update path is now exercised before publishing: a real clone at the
  previous tag runs the real batch against the real remote, and the release is
  only cut once the old process is confirmed to exit leaving nothing on screen


## [0.6.19] - 2026-08-20

### Fixed
- **A password ending with `@` broke the connection test.** Testing a remote MySQL
  connection failed with `Can't connect to MySQL server on '@192.168.86.30'
  ([Errno 11003] getaddrinfo failed)` — an `@` glued to the address, which of
  course does not resolve, so no packet ever left the machine. Five hand-rolled
  parsers all split the URL on the *first* `@`; the userinfo ends at the *last*
  one, and the path only starts after it. Saving and browsing were unaffected
  because stored connection strings carry no credentials — only the Test button
  injects them
  - `split_db_url()` is now the single parser (last-`@` rule, `/` in passwords,
    IPv6 literals, query params, percent decoding); the four copies are gone
  - credentials are percent-encoded when the test URL is built, so a raw `@`
    never produces a malformed URL in the first place
- **Closing the app left an empty frame on screen, or skipped its cleanup.** With
  `easy_resize=True` the visible top-level widget is the resize wrapper and the
  window sits inside it. Only the inner window's close was handled, leaving the
  two paths broken in opposite ways: the title-bar X skipped geometry save,
  manager cleanup and any pending update entirely, while the File menu and the
  updater tore the app down but left the wrapper visible and the process alive
- **The reachability probe could get the client IP blocked by MySQL** (error 1129,
  `max_connect_errors`). MySQL speaks first, so opening a socket on 3306 and
  closing it without answering the handshake counts as an aborted connection.
  The connection dialog no longer probes before connecting — the driver's own
  error is more precise and `parse_connection_error` already classifies it. Where
  the probe remains, it drains and shuts down cleanly, sending a FIN rather than
  the RST that network monitoring reported as coming from the client

### Added
- `tests/test_connection_url_parsing.py` — covers the reported URL verbatim and
  the credential-less shape actually stored, so existing connections stay untouched


## [0.6.18] - 2026-08-20

### Fixed
- **The in-app updater generated a batch file cmd refused to parse.** The console
  flashed and closed instantly and the app was left on a frozen grey window, with
  no Python traceback because the failure happened in `cmd`. Inside the
  `if not exist ".git" (` block, the line `echo This install is standalone
  (no .git folder).` had its closing parenthesis terminate the block, leaving a
  stray `.` behind. Since `cmd` parses a parenthesised block before executing it,
  this killed the batch on **every** install, including healthy git ones where
  that branch is never taken
  - Also removed two `::` comments with unbalanced parentheses and an em dash:
    the file is written as UTF-8 but read by `cmd` under the OEM codepage
- **A failed update launch could strand the app.** `_run_update_on_quit()` ran
  unprotected and before the close event: any exception was invisible under
  `pythonw.exe` and skipped the close, leaving the window up with its signals
  disconnected and its managers torn down. It is now wrapped, logged with its
  traceback, reported to the user with a pointer to `scripts/_force_update.bat`,
  and the window always closes

### Added
- `tests/test_update_batch.py`: renders the generated batch and rejects unescaped
  parentheses inside an `if (...)` block and any non-ASCII character. Both guards
  were mutation-tested against the bug that shipped
- `docs/RELEASE_CHECKLIST.md` and a pointer in `CONTRIBUTING.md`: publishing needs
  a tagged GitHub release, not just a push — the app reads `releases/latest`


## [0.6.17] - 2026-08-20

### Added
- **ER diagrams as a workspace resource**: diagrams can be attached to a workspace like every other
  resource type (new `project_er_diagrams` junction table, migration 13)
  - Right-click a diagram to add/remove it from workspaces, or a connection/database node to add all
    the diagrams below it at once
  - New "ER Diagrams" branch in the workspace tree, with a rendered preview in its own tab
  - `ERDiagramManager` exposes `show_diagram()`, `render_diagram()` and `get_diagram_context_actions()`
    so consumers delegate instead of duplicating the actions
- **Diagram tree**: the diagram list is now a connection -> database -> diagram tree
- **Rename a diagram** from the tree, via a targeted UPDATE that does not commit pending layout edits
- **Explicit save for diagrams**: an unsaved-changes indicator plus a Save/Discard/Cancel prompt when
  switching diagrams. Adding/removing tables and toggling Group FKs no longer write to the database
  behind the user's back
- **Missing icon warning**: a missing icon now logs a warning naming the expected `.svg` file instead
  of silently falling back to the red placeholder
- `docs/ER_DIAGRAMS_ROUTING.md`: normative specification of the FK routing rules (R1..R6) and shared
  vocabulary

### Changed
- **FK auto-routing rewritten**: straight line > L-path > Z-path, instead of forcing parallel sides on
  every diagonal pair. `_compute_line_offsets` (385 lines) split into 11 named methods
  - A straight link is only kept when it does not push an anchor into a corner
  - Anchors constrained by an included edge impose their middle; the rest spread homogeneously
- **Save icon**: the toolbar uses a floppy disk icon instead of a star
- FK hover overlay extracted to `er_diagram/hover_overlay.py`, shared by the editing view and previews

### Fixed
- **Reachability probe scanned unrelated ports**: the probe never extracted the port and swept
  `[1433, 3306, 5432, 27017, 1521, 445]` on every remote server, so a MySQL test knocked on the SQL
  Server port and on SMB. It now only tests the port the connection actually uses
- **Host mis-parsed when the password contains `@` or `/`**: the connection string was split on the
  first `@`, yielding a nonexistent host and reporting a working server as unreachable
- **Flattened fields in the SQL Server connection dialog**: the dialog opened shorter than its content
  required and the deficit was absorbed by the text boxes (9 px instead of 26). Connection dialogs now
  open at least as tall as they need
- **Oblique FK segments**: waypoints saved under a different side assignment produced diagonal segments
  and a first segment running back inside the table. Restored chains are validated against the
  orthogonality invariant and discarded when incompatible
- **Stale diagram preview**: a preview left open in the workspace kept showing the layout it was built
  with; it is now revalidated on save, on view switch and on refresh
- Read-only previews could still be moved: the view's unfreeze safety net undid the freeze on first click


## [0.5.2] - 2025-12-21

### Added
- **Update on Quit feature**: When an update is available, users can choose to update automatically when closing the app
  - Opens terminal window with `git pull && uv sync` commands
  - Cross-platform support (Windows cmd, macOS Terminal, Linux terminals)
- **Git safe.directory handling**: Automatically fixes "dubious ownership" error on Windows drives

### Fixed
- **Dynamic version display**: About dialog and Help page now use version from `pyproject.toml` instead of hardcoded value
- **Update dialog**: Now has three buttons (Update on Quit, View on GitHub, Remind Later) instead of two

## [0.5.1] - 2025-12-21

### Added
- **DataExplorer file loading**: Full implementation using existing `data_loader.py`
  - CSV files with automatic encoding and separator detection
  - JSON files with row-keyed object detection (`{"id1": {...}, "id2": {...}}` → table)
  - Excel files (.xlsx, .xls) support
  - Text files with encoding detection
  - Large dataset warning (> 100k rows)
- **Open in file explorer**: Cross-platform support (Windows/Mac/Linux)
- **Add File Root dialog**: Connected to existing `EditRootFolderDialog`
- **New translation keys**: 20+ keys added to EN and FR language files

### Improved
- **JSON row-keyed detection**: Objects with dict values are now correctly displayed as tables
  - Adds `_id` column with original keys for traceability
  - Detects common keys across sub-objects

### Fixed
- DataExplorer no longer shows placeholder data - uses real file content

## [0.5.0] - 2025-12-21

### Added
- Theme opacity system (Selected_Opacity, Hover_Opacity)
- IconSidebar theming integration
- Splash screen with 4-second minimum display
- Automatic update check on startup (24h cooldown)

### Changed
- Major UI refactoring from TKinter to PySide6
- 60% code reduction through intelligent patterns

## [0.4.0] - 2025-12-10

### Fixed
- **Multi-column sorting in CustomDataGridView**: Completely rewrote sorting algorithm using Python's stable sort
  - Fixed broken logic where ASC and DESC used the same values
  - Reduced code from 82 lines to 45 lines
  - Sorting now properly works with multiple columns using Ctrl+Click
- **Column auto-sizing**: Fixed columns not respecting width settings
  - Added `stretch=False` to force Treeview columns to respect width parameter
  - Columns now properly auto-size to content width
- **Fullscreen mode sorting**: Added click handlers for column headers in fullscreen
  - New `_on_fullscreen_header_click` method
  - New `_refresh_fullscreen_display` method
  - Fullscreen now supports full sorting functionality
- **Saved Queries execution**: Fixed queries redirecting to Database Manager
  - Queries now execute locally in Saved Queries Manager
  - Restored result grid display
  - Added `_connect_sqlite` method for SQLite connections
  - Fixed connection handling for both SQLite and other databases
- **Fullscreen consistency**: Removed custom fullscreen implementation in Data Explorer
  - Deleted 51 lines of duplicate code
  - All views now use consistent fullscreen behavior from CustomDataGridView

## [0.3.0] - 2025-12-10

### Added
- **Automatic Update Checker**: Checks GitHub for new releases on startup
  - 24-hour cooldown after dismissal to avoid notification spam
  - Status bar notification with clickable link to details
  - Manual check option in Help menu
- **Update Dialog** with detailed release notes and instructions
  - View release on GitHub button
  - "Update on Quit" feature for automatic update when closing app
  - "Remind Tomorrow" option to defer update
- **One-Click Update Script**: `uv run run.py --update`
  - Automatically runs `git pull` and `uv sync`
  - Opens in new terminal window with progress display
  - Error handling with fallback to manual instructions
- **Enhanced Status Bar**:
  - Now visible at bottom of window
  - Shows "Your version is up to date" / "Votre version est à jour"
  - Update notifications in bold dark green for better readability
  - Internationalized messages (EN/FR)

### Changed
- Improved status bar visibility and positioning
- Update notifications now use bold dark green text instead of orange

## [0.2.0] - 2025-12-09

### Added
- Multi-database support (SQL Server, SQLite, PostgreSQL)
- Advanced SQL formatter with 4 styles:
  - Expanded (one column per line)
  - Compact (multiple columns per line)
  - Comma First (commas at beginning)
  - Aligned (keywords and operators aligned)
- Project organization system
- Query management with folders and favorites
- Theme customization with built-in themes
- Theme editor for creating custom themes
- Internationalization support (i18n)
- Language switching (EN/FR)
- Data explorer with search and filter
- File root manager for data lake operations
- Preferences dialog with multiple tabs
- Context menus for database objects
- Export results (CSV, Excel, JSON)
- Query history
- Syntax highlighting for SQL
- Connection manager
- Help viewer with embedded documentation

### Changed
- Rebranded from "Load_Data_Lake" to "DataForge Studio"
- Migrated configuration from JSON to SQLite
- Improved UI with modern tkinter widgets
- Enhanced logging system with filters

### Fixed
- Various bug fixes and stability improvements

## [0.1.0] - 2024-12-08

### Added
- Initial release as "Load_Data_Lake"
- Basic file dispatcher
- Data loader for SQL Server
- Simple GUI interface
- CLI support

[Unreleased]: https://github.com/Lestat2Lioncourt/data-forge-studio/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/Lestat2Lioncourt/data-forge-studio/releases/tag/v0.4.0
[0.3.0]: https://github.com/Lestat2Lioncourt/data-forge-studio/releases/tag/v0.3.0
[0.2.0]: https://github.com/Lestat2Lioncourt/data-forge-studio/releases/tag/v0.2.0
[0.1.0]: https://github.com/Lestat2Lioncourt/data-forge-studio/releases/tag/v0.1.0
