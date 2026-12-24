// Drive the same listbox as the user, including menus inside modal dialogs.
export async function choose(control, value) {
  if ((await control.getAttribute('aria-expanded')) !== 'true') await control.click()
  const option = control
    .page()
    .getByRole('option')
    .and(control.page().locator('[data-value="' + value + '"]'))
  await option.click()
}
