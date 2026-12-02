const typicalPlanLink = document.querySelector('[data-open-typical]');
const typicalPlanPanel = document.getElementById('typical-plans');

if (typicalPlanLink && typicalPlanPanel) {
    typicalPlanLink.addEventListener('click', () => {
        typicalPlanPanel.open = true;
        typicalPlanPanel.querySelector('summary').focus({preventScroll: true});
    });
    if (window.location.hash === '#typical-plans') typicalPlanPanel.open = true;
}
