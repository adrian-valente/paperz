"""Human notes service (design §4.6 ``user_paper_state.note_md``; follow-up round R5).

One private Markdown note per (user, paper), stored on the existing ``user_paper_state`` table
(no migration). The CRUD lives in :mod:`paperz.notes.service`; the HTTP layer is the notes
section appended to :mod:`paperz.api.papers`.
"""
