# Proof runs for #1237 (MO-1412)

## Red (origin/main)
`No module named` / missing `-k repost` cases

## Green (branch)
`python3 -m unittest tests.test_size_status -k repost` — OK
`python3 -m unittest tests.test_size_status` — 9 OK
