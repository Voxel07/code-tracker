"""Desktop view of the indexed symbols, relationships and source snapshots."""

from contextlib import closing
import json
from pathlib import Path
import shlex
import tkinter as tk
from tkinter import ttk

from build_model import BuildError
from code_index import connect


GRAPH_BACKGROUND = '#f1f5f9'
INK = '#172c43'
MUTED = '#4d647c'
ACCENT = '#2563a0'


def list_panel(parent, select, *, horizontal=False):
    frame = ttk.Frame(parent)
    items = tk.Listbox(frame, activestyle='none', exportselection=False, borderwidth=0,
                       highlightthickness=0, selectbackground=ACCENT)
    scroll = ttk.Scrollbar(frame, command=items.yview)
    items.configure(yscrollcommand=scroll.set)
    frame.rowconfigure(0, weight=1)
    frame.columnconfigure(0, weight=1)
    items.grid(row=0, column=0, sticky='nsew')
    scroll.grid(row=0, column=1, sticky='ns')
    if horizontal:
        xscroll = ttk.Scrollbar(frame, orient='horizontal', command=items.xview)
        items.configure(xscrollcommand=xscroll.set)
        xscroll.grid(row=1, column=0, sticky='ew')
    items.bind('<<ListboxSelect>>', lambda _event: select())
    return frame, items


class Explorer:
    def __init__(self, window, db):
        self.window = window
        self.db = db
        self.history = []
        self.current = None
        self.neighbors = ([], [])
        self.results = []
        self.site_rows = []
        self.product = tk.StringVar()
        self.search = tk.StringVar()
        self.scope = tk.StringVar(value='All')
        self.relationship = tk.StringVar(value='All')
        self.context = tk.StringVar()
        self.site_title = tk.StringVar(value='Locations')
        self.source_title = tk.StringVar(value='Source')
        self.search_count = tk.StringVar()
        self.search_job = None
        self.selected_unit = None
        self.visible_path = None

        window.title('Code Tracker')
        window.geometry('1360x820')
        window.minsize(960, 550)
        style = ttk.Style(window)
        style.theme_use('clam')
        style.configure('Title.TLabel', font=('TkDefaultFont', 13, 'bold'), foreground=INK)
        style.configure('Hint.TLabel', foreground=MUTED)
        style.configure('Toolbar.TFrame', padding=(12, 9))

        toolbar = ttk.Frame(window, style='Toolbar.TFrame')
        toolbar.pack(fill='x')
        ttk.Label(toolbar, text='Code Tracker', style='Title.TLabel').pack(side='left', padx=(0, 18))
        ttk.Label(toolbar, text='Product').pack(side='left', padx=(0, 6))
        products = [row['name'] for row in db.execute('SELECT name FROM products ORDER BY name')]
        picker = self.combo(toolbar, self.product, products, 18, self.switch_product)
        picker.pack(side='left')
        self.back_button = ttk.Button(toolbar, text='Back', width=6, command=self.go_back)
        self.back_button.pack(side='left', padx=9)
        ttk.Label(toolbar, textvariable=self.context, style='Hint.TLabel').pack(side='left', padx=5)
        self.diagnostics_button = ttk.Button(toolbar, command=self.show_diagnostics)
        self.diagnostics_button.pack(side='right')

        panels = ttk.Panedwindow(window, orient='horizontal')
        panels.pack(fill='both', expand=True, padx=8, pady=(0, 8))
        left = ttk.Frame(panels, width=245, padding=6)
        middle = ttk.Frame(panels, width=630, padding=6)
        right = ttk.Frame(panels, width=430, padding=6)
        panels.add(left, weight=1)
        panels.add(middle, weight=4)
        panels.add(right, weight=3)

        ttk.Label(left, text='Search', style='Title.TLabel').pack(anchor='w')
        self.search_input = ttk.Entry(left, textvariable=self.search)
        self.search_input.pack(fill='x', pady=6)
        self.search_input.bind('<Return>', self.open_first_result)
        self.combo(left, self.scope, ['All', 'Symbols', 'Files'], 10,
                   self.refresh_search).pack(fill='x')
        ttk.Label(left, textvariable=self.search_count, style='Hint.TLabel').pack(anchor='w', pady=6)
        result_panel, self.result_list = list_panel(left, self.choose_result, horizontal=True)
        result_panel.pack(fill='both', expand=True)

        graph_toolbar = ttk.Frame(middle)
        graph_toolbar.pack(fill='x', pady=(0, 6))
        ttk.Label(graph_toolbar, text='Relationships', style='Title.TLabel').pack(side='left')
        self.combo(graph_toolbar, self.relationship,
                   ['All', 'Calls', 'References', 'Includes', 'Declares', 'Contains'], 12,
                   self.refresh_graph).pack(side='right')

        graph_frame = ttk.Frame(middle)
        graph_frame.pack(fill='both', expand=True)
        graph_frame.columnconfigure(0, weight=1)
        graph_frame.rowconfigure(0, weight=1)
        self.graph = tk.Canvas(graph_frame, width=480, height=370, background=GRAPH_BACKGROUND,
                               highlightthickness=0, yscrollincrement=20)
        graph_scroll = ttk.Scrollbar(graph_frame, command=self.graph.yview)
        self.graph.configure(yscrollcommand=graph_scroll.set)
        self.graph.grid(row=0, column=0, sticky='nsew')
        graph_scroll.grid(row=0, column=1, sticky='ns')
        self.graph.bind('<Configure>', lambda _event: self.draw_graph())
        self.graph.bind('<Button-4>', lambda _event: self.graph.yview_scroll(-2, 'units'))
        self.graph.bind('<Button-5>', lambda _event: self.graph.yview_scroll(2, 'units'))

        sites_header = ttk.Frame(middle)
        sites_header.pack(fill='x', pady=(10, 5))
        ttk.Label(sites_header, textvariable=self.site_title, style='Title.TLabel').pack(side='left')
        ttk.Button(sites_header, text='Show all sites', command=self.show_all_sites).pack(side='right')
        site_panel, self.sites = list_panel(middle, self.choose_site, horizontal=True)
        self.sites.configure(height=7)
        site_panel.pack(fill='x')

        source_header = ttk.Frame(right)
        source_header.pack(fill='x', pady=(0, 6))
        self.command_button = ttk.Button(source_header, text='Compile command', command=self.show_command)
        self.command_button.pack(side='right')
        ttk.Label(source_header, text='Source', style='Title.TLabel').pack(side='left')
        ttk.Label(right, textvariable=self.source_title, style='Hint.TLabel', wraplength=365).pack(anchor='w')
        source_frame = ttk.Frame(right)
        source_frame.pack(fill='both', expand=True, pady=(6, 0))
        source_frame.columnconfigure(0, weight=1)
        source_frame.rowconfigure(0, weight=1)
        self.source = tk.Text(source_frame, width=38, wrap='none', font='TkFixedFont',
                              background='#fff', foreground=INK, padx=8, pady=5,
                              borderwidth=0, highlightthickness=0, state='disabled')
        self.source.grid(row=0, column=0, sticky='nsew')
        self.source.tag_configure('active_line', background='#d7e9fb')
        yscroll = ttk.Scrollbar(source_frame, command=self.source.yview)
        yscroll.grid(row=0, column=1, sticky='ns')
        xscroll = ttk.Scrollbar(source_frame, orient='horizontal', command=self.source.xview)
        xscroll.grid(row=1, column=0, sticky='ew')
        self.source.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)

        self.search.trace_add('write', self.schedule_search)
        window.bind('<Control-f>', lambda _event: self.search_input.focus_set())
        if products:
            self.product.set(products[0])
            self.switch_product()

    @staticmethod
    def combo(parent, variable, values, width, command):
        picker = ttk.Combobox(parent, state='readonly', textvariable=variable, values=values, width=width)
        picker.bind('<<ComboboxSelected>>', lambda _event: command())
        return picker

    def switch_product(self):
        product = self.product.get()
        row = self.db.execute('SELECT * FROM products WHERE name = ?', (product,)).fetchone()
        self.context.set(f"{row['target']}  ·  {row['configuration'] or 'Default'}")
        count = self.db.execute('SELECT count(*) FROM diagnostics WHERE product = ?', (product,)).fetchone()[0]
        self.diagnostics_button.configure(text=f'Diagnostics ({count})')
        self.history.clear()
        self.current = None
        self.visible_path = None
        self.refresh_search()
        self.show_source(None, None, None)
        main = self.db.execute("SELECT id FROM nodes WHERE product = ? AND name = 'main()' LIMIT 1",
                               (product,)).fetchone()
        if main or self.results:
            self.open_node(main['id'] if main else self.results[0]['id'])
        else:
            self.refresh_graph()
            self.show_all_sites()
            self.back_button.state(['disabled'])

    def schedule_search(self, *_args):
        if self.search_job:
            self.window.after_cancel(self.search_job)
        self.search_job = self.window.after(130, self.refresh_search)

    def refresh_search(self):
        if self.search_job:
            self.window.after_cancel(self.search_job)
            self.search_job = None
        term = self.search.get().strip()
        category = self.scope.get()
        restriction = {'All': '', 'Files': "AND kind = 'File'", 'Symbols': "AND kind <> 'File'"}[category]
        self.results = self.db.execute(f'''
            SELECT id, name, kind FROM nodes WHERE product = ? {restriction}
            AND (instr(lower(name), lower(?)) > 0 OR (kind = 'File' AND instr(lower(id), lower(?)) > 0))
            ORDER BY kind = 'File', lower(name), id LIMIT 251
        ''', (self.product.get(), term, term)).fetchall()
        self.result_list.delete(0, 'end')
        self.search_count.set('First 250 matches' if len(self.results) > 250 else f'{len(self.results)} matches')
        for row in self.results[:250]:
            label = row['id'][5:] if row['kind'] == 'File' else f"{row['name']}  ·  {row['kind']}"
            self.result_list.insert('end', label)

    def open_first_result(self, _event):
        if self.search_job:
            self.refresh_search()
        if self.results:
            self.open_node(self.results[0]['id'])

    def choose_result(self):
        selected = self.result_list.curselection()
        if selected:
            self.open_node(self.results[selected[0]]['id'])

    def open_node(self, identity, *, remember=True):
        row = self.db.execute('SELECT * FROM nodes WHERE product = ? AND id = ?',
                              (self.product.get(), identity)).fetchone()
        if row is None:
            return
        if remember and self.current and self.current['id'] != identity:
            self.history.append(self.current['id'])
        self.current = row
        self.graph.yview_moveto(0)
        self.refresh_graph()
        self.show_all_sites()
        if row['kind'] == 'File':
            self.show_source(identity[5:], 1, None)
        elif self.site_rows:
            self.sites.selection_set(0)
            self.choose_site()
        else:
            self.show_source(None, None, None)
        self.back_button.state(['!disabled'] if self.history else ['disabled'])

    def go_back(self):
        if self.history:
            self.open_node(self.history.pop(), remember=False)

    def refresh_graph(self):
        sides = []
        if self.current:
            role = self.relationship.get()
            for origin, other in (('destination', 'source'), ('source', 'destination')):
                sides.append(self.db.execute(f'''
                    SELECT nodes.id, nodes.name, edges.role, count(*) AS sites
                    FROM edges JOIN units ON units.id = edges.unit
                    JOIN nodes ON nodes.product = units.product AND nodes.id = edges.{other}
                    WHERE units.product = ? AND edges.{origin} = ? AND (? = 'All' OR edges.role = ?)
                    GROUP BY nodes.id, nodes.name, edges.role ORDER BY lower(nodes.name), edges.role
                ''', (self.product.get(), self.current['id'], role, role)).fetchall())
        self.neighbors = sides if sides else ([], [])
        self.draw_graph()

    def draw_graph(self):
        graph = self.graph
        graph.delete('all')
        width = max(graph.winfo_width(), 300)
        if not self.current:
            graph.create_text(width / 2, 50, text='Choose a search result to explore its relationships.', fill=MUTED)
            return
        left, right = self.neighbors
        pad = 12
        card_width = (width - 6 * pad) / 3
        center_x = width / 2
        xs = (pad + card_width / 2, width - pad - card_width / 2)
        height = 64 + max(len(left), len(right), 1) * 66
        graph.configure(scrollregion=(0, 0, width, height))
        graph.create_text(xs[0], 19, text='Incoming', fill=MUTED)
        graph.create_text(xs[1], 19, text='Outgoing', fill=MUTED)
        for side, rows in enumerate((left, right)):
            x = xs[side]
            for index, row in enumerate(rows):
                y = 66 + index * 66
                near = x + card_width / 2 if side == 0 else x - card_width / 2
                far = center_x - card_width / 2 if side == 0 else center_x + card_width / 2
                coords = (near, y, far, 66) if side == 0 else (far, 66, near, y)
                graph.create_line(*coords, fill='#8ba4bf', arrow='last', width=1.5)
            for index, row in enumerate(rows):
                y = 66 + index * 66
                tag = f'node-{side}-{index}'
                edge = f'edge-{side}-{index}'
                label = self.clipped(row['name'], card_width)
                self.card(x, y, card_width, label, tag=tag)
                graph.create_text(x, y + 28, text=f"{row['role']} · {row['sites']}", fill=ACCENT, tags=edge)
                graph.tag_bind(tag, '<Button-1>', lambda _event, node=row['id']: self.open_node(node))
                graph.tag_bind(edge, '<Button-1>', lambda _event, item=row, direction=side:
                               self.show_edge_sites(item, direction))
        self.card(center_x, 66, card_width, self.clipped(self.current['name'], card_width), active=True)
        graph.create_text(center_x, 95, text=self.current['kind'], fill=MUTED)

    @staticmethod
    def clipped(name, width):
        limit = max(8, int(width / 7) - 2)
        return name if len(name) <= limit else name[:limit - 1] + '…'

    def card(self, x, y, width, label, *, active=False, tag='center'):
        self.graph.create_rectangle(x - width / 2, y - 15, x + width / 2, y + 15,
                                    fill=ACCENT if active else '#fff', outline='#a6bbce', tags=tag)
        self.graph.create_text(x, y, text=label, fill='#fff' if active else INK, tags=tag)

    def show_all_sites(self):
        if not self.current:
            self.set_sites('Locations', [])
            return
        identity = self.current['id']
        product = self.product.get()
        rows = self.db.execute('''
            SELECT locations.*, units.target FROM locations JOIN units ON units.id = locations.unit
            WHERE product = ? AND node = ? ORDER BY role DESC, path, line, column, target
        ''', (product, identity)).fetchall()
        if not rows and self.current['kind'] != 'File':
            rows = self.db.execute('''
                SELECT edges.*, units.target FROM edges JOIN units ON units.id = edges.unit
                WHERE product = ? AND destination = ? ORDER BY path, line, column, target
            ''', (product, identity)).fetchall()
        self.set_sites('Locations', rows)

    def show_edge_sites(self, row, side):
        source, destination = ((row['id'], self.current['id']) if side == 0
                               else (self.current['id'], row['id']))
        rows = self.db.execute('''
            SELECT edges.*, units.target FROM edges JOIN units ON units.id = edges.unit
            WHERE units.product = ? AND edges.source = ? AND edges.destination = ? AND edges.role = ?
            ORDER BY path, line, column, target
        ''', (self.product.get(), source, destination, row['role'])).fetchall()
        self.set_sites(row['role'] + ' · locations', rows)
        if rows:
            self.sites.selection_set(0)
            self.choose_site()

    def show_diagnostics(self):
        rows = self.db.execute('''
            SELECT diagnostics.*, units.target FROM diagnostics LEFT JOIN units ON units.id = diagnostics.unit
            WHERE diagnostics.product = ? ORDER BY severity DESC, diagnostics.id
        ''', (self.product.get(),)).fetchall()
        self.set_sites('Diagnostics' if rows else 'No diagnostics', rows)
        if rows:
            self.sites.selection_set(0)
            self.choose_site()

    def set_sites(self, title, rows):
        self.site_rows = rows
        self.site_title.set(title)
        self.sites.delete(0, 'end')
        for row in rows:
            path = f"{Path(row['path']).name}:{row['line'] or 1}" if row['path'] else ''
            target = row['target'] or ''
            label = row['message'] if 'message' in row.keys() else row['role']
            self.sites.insert('end', '  ·  '.join(part for part in (label, path, target) if part))

    def choose_site(self):
        selected = self.sites.curselection()
        if selected:
            row = self.site_rows[selected[0]]
            self.show_source(row['path'], row['line'], row['unit'])

    def show_source(self, path, line, unit):
        self.selected_unit = unit
        self.command_button.state(['!disabled'] if unit else ['disabled'])
        self.source_title.set(path or 'Select a source location')
        self.source.configure(state='normal')
        self.source.tag_remove('active_line', '1.0', 'end')
        if self.visible_path != path or not path:
            row = self.db.execute('SELECT content FROM files WHERE product = ? AND path = ?',
                                  (self.product.get(), path)).fetchone()
            self.source.delete('1.0', 'end')
            if row and row['content'] is not None:
                text = '\n'.join(f'{number:5}  {code}'
                                 for number, code in enumerate(row['content'].split('\n'), 1))
                self.source.insert('1.0', text)
            elif path:
                self.source.insert('1.0', 'Source snapshot unavailable.')
            self.visible_path = path
        if line:
            self.source.tag_add('active_line', f'{line}.0', f'{line + 1}.0')
            self.source.see(f'{line}.0')
        self.source.configure(state='disabled')

    def show_command(self):
        row = self.db.execute('SELECT * FROM units WHERE id = ?', (self.selected_unit,)).fetchone()
        if row:
            popup = tk.Toplevel(self.window)
            popup.title('Compile command')
            view = tk.Text(popup, wrap='word', width=90, height=14, padx=12, pady=10)
            view.pack(fill='both', expand=True)
            view.insert('1.0', f"Target  {row['target']}\nBuild  {row['build_dir']}\n"
                        f"Directory  {row['directory']}\n\n{shlex.join(json.loads(row['arguments']))}")
            view.configure(state='disabled')


def launch(database):
    if not database.is_file():
        raise BuildError(f'No index at {database}. Index a product first.')
    with closing(connect(database, read_only=True)) as db:
        if not db.execute('SELECT 1 FROM products LIMIT 1').fetchone():
            raise BuildError('The index has no products. Index a product first.')
        try:
            window = tk.Tk()
        except tk.TclError as error:
            raise BuildError(f'Cannot open the desktop explorer: {error}') from error
        Explorer(window, db)
        window.mainloop()
